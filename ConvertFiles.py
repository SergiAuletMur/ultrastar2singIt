import csv
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import xml.etree.cElementTree as Et
from pathlib import Path
from xml.dom import minidom

import unicodedata

import PitchAnalyzer
import SupportedFormats
import UltrastarToSingit
import data.repository.DlcRepository as repository
from ConfigLoader import load_config, load_default_config

XML_FORMAT = 'xml'
JSON_FORMAT = 'json'

SLOW = "slow"
FAST = "fast"

PITCH_MIN = 43
PITCH_MAX = 81

PREVIEW_MAX_DURATION = 30

MIN_VALID_BK2_BYTES = 16 * 1024

# binkc exits with 8005 ("rejected its command line") when a switch does not exist in the
# installed RAD build (the current one rejects /( /)), so the sets go from the one accepted
# in the 2025 tests down to the bare /# one
BINK_SWITCH_SETS = (
    ('/V200', '/L-1', '{rate}', '/#'),
    ('/V200', '/L-1', '{rate}', '/O', '/#'),
    ('/V200', '/(1280', '/)720', '/L-1', '{rate}', '/#'),
    ('/V200', '/(1280', '/)720', '/L-1', '{rate}', '/O', '/#'),
    ('/V200', '{rate}', '/#'),
    ('{rate}', '/#'),
    ('/O', '/#'),
    ('/#',),
)
_bink_switch_set = None

SONG_DLC_FILE = 'SongsDLC.tsv'
NAME_TXT_FILE = 'name.txt'

MUSIC_GENRE_LIST = ['Pop', 'Rap', 'Rock', 'Ballad', 'Electro']

# File handler — always active, captures ERROR+ to error.log
_file_handler = logging.FileHandler('error.log', mode='a')
_file_handler.setLevel(logging.ERROR)
_file_handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s: %(message)s'))
logging.getLogger().addHandler(_file_handler)
logging.getLogger().setLevel(logging.DEBUG)

logger = logging.getLogger(__name__)

_ffmpeg_path = 'ffmpeg'
_ffprobe_path = 'ffprobe'
_rad_path = None
_output_dir = ''
_input_dir = ''


def _is_title_id_name(name: str) -> bool:
    """Output folders are named after TitleIDs; anything else means the folder is not ours."""
    return re.fullmatch(r'[0-9A-F]{16}', name) is not None


def _init_paths(cfg) -> None:
    """Set module-level tool / folder paths from the resolved config."""
    global _ffmpeg_path, _ffprobe_path, _rad_path, _output_dir, _input_dir

    # ffmpeg / ffprobe
    if cfg.tools.ffmpeg_path:
        _ffmpeg_path = str(cfg.tools.ffmpeg_path)
        candidate = str(Path(_ffmpeg_path).parent / 'ffprobe.exe')
        _ffprobe_path = candidate if os.path.isfile(candidate) else 'ffprobe'
    else:
        _ffmpeg_path = 'ffmpeg'
        _ffprobe_path = 'ffprobe'

    # RAD Video Tools
    _rad_path = str(cfg.tools.rad_path) if cfg.tools.rad_path else None

    # Folders
    _input_dir = str(cfg.folders.input) if cfg.folders.input else os.getcwd()
    _output_dir = str(cfg.folders.output) if cfg.folders.output else os.path.join(os.getcwd(), '_Patch')
    if os.path.isdir(_output_dir):
        for entry in os.listdir(_output_dir):
            if os.path.isfile(os.path.join(_output_dir, entry)) or not _is_title_id_name(entry):
                # chosen folder contains unknown files or folders, append _Patch subfolder to path and approve
                _output_dir = os.path.join(_output_dir, "_Patch")
                break


def resolve_config(cfg):
    """Fill in missing values from the DLC database where possible."""
    dlc_id = str(cfg.dlc.id) if cfg.dlc.id else None
    if dlc_id:
        dlc_entity = repository.get_by_dlc_id(dlc_id)
        if dlc_entity:
            cfg.core.id = dlc_entity.core_id
            cfg.dlc.json_name = dlc_entity.dlc_json_name
    return cfg


def get_output_format(cfg) -> str:
    """JSON_FORMAT when dlc.json_name is set, else XML_FORMAT."""
    return JSON_FORMAT if cfg.dlc.json_name else XML_FORMAT


def _is_blank(value) -> bool:
    return not (value and not str(value).isspace())


def _prepare_writable(path: str) -> None:
    """copy2 keeps the source mode, and files dumped from the SD are often read-only."""
    try:
        os.chmod(path, os.stat(path).st_mode | stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


def _open_with_retry(path: str, mode: str, **kwargs):
    """Windows keeps files locked for a moment while OneDrive, antivirus or explorer touch them."""
    for attempt in range(5):
        try:
            return open(path, mode, **kwargs)
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.4)


def sanitize_name(name):
    name = re.sub(r'\[.*?\]', '', name)
    name = ''.join(c for c in unicodedata.normalize('NFD', name)
                  if unicodedata.category(c) != 'Mn')
    name = name.replace('...', '')
    name = name.replace('…', '')
    name = re.sub(r"[!?#$%'\"\u2018\u2019\u00B4`\u201C\u201D()\[\]]", '', name)
    return ' '.join(name.split()).strip()


def rename_folders_physically():
    logger.info("Sanitizing folder names...")
    input_path = Path(_input_dir)
    current_dirs = [x for x in input_path.iterdir() if x.is_dir()]

    for folder in current_dirs:
        old_name = folder.name
        if old_name.startswith(('_', '.')):
            continue

        new_name = sanitize_name(old_name)

        if old_name != new_name:
            try:
                folder.rename(folder.parent / new_name)
                logger.info(f"Folder renamed: '{old_name}' -> '{new_name}'")
            except Exception as e:
                logger.error(f"Error while trying to rename {old_name}: {e}")


def construct_name_id_from_directory_name(dir_long_name) -> str:
    split_dir_name = dir_long_name.split(' - ', 1)
    artist_dir_name = strip_accents(split_dir_name[0])
    title_dir_name = strip_accents(split_dir_name[1])
    artist_caps = [word[0].upper() for word in artist_dir_name.split()]
    artist_cap = ''.join(artist_caps)
    title_lower = ''.join(e.lower() for e in title_dir_name if e.isalnum())
    # the game only takes plain ASCII letters and digits as song ids
    song_id = ''.join(c for c in artist_cap + title_lower if c.isascii() and c.isalnum())
    if not song_id:
        song_id = 'Song' + hashlib.md5(dir_long_name.encode('utf-8')).hexdigest()[:8]
    return song_id


def strip_accents(s):
    return ''.join(c for c in unicodedata.normalize('NFD', s)
                   if unicodedata.category(c) != 'Mn')


def find_folders_to_convert():
    input_path = Path(_input_dir)
    dir_to_convert = [x.name for x in input_path.iterdir() if x.is_dir()]
    dir_to_convert = [x for x in dir_to_convert if not x.startswith(('_', '.')) and ' - ' in x]
    # stable order keeps the UID assignment in SongsDLC.tsv identical between runs
    return sorted(dir_to_convert, key=str.lower)


def delete_output_folder() -> bool:
    """Removes the output folder; returns False when it could not be fully removed."""
    try:
        if os.path.exists(_output_dir):
            logger.info(f"Removing existing output directory: {_output_dir}")
            shutil.rmtree(_output_dir)
            logger.info("Output directory successfully removed")
    except PermissionError:
        logger.error("Error: Could not delete output folder - permission denied")
        return False
    except Exception as e:
        logger.error(f"Error deleting output folder: {e}")
        return False
    return not os.path.exists(_output_dir)


def get_duration(path_to_song):
    result = subprocess.run(
        [_ffprobe_path, '-v', 'error', '-show_entries',
         'format=duration', '-of',
         'default=noprint_wrappers=1:nokey=1', path_to_song],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL
    )
    return float(result.stdout)


def create_still_video_from_cover_image(files_jpg, files_txt, list_in_dir, output_mp4_file_name, song_duration, txt_data):
    logger.info('creating static video: ' + output_mp4_file_name)
    file = txt_data.get('COVER', None)
    if file:
        file = os.path.join(os.path.dirname(os.fspath(files_txt[-1])), file)
        if not os.path.isfile(file):
            file = files_jpg[0]
    else:
        file = files_jpg[0]
    target_size_mb = 10
    target_bitrate_kbps = int((target_size_mb * 8192) / song_duration)
    complex_filter = (
        "split[bg][fg];"
        "[bg]scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,gblur=sigma=10[bg_blurred];"
        "[fg]scale='if(gt(iw/ih,1280/720),min(iw,1280),-1)':'if(gt(iw/ih,1280/720),-1,min(ih,720))':force_original_aspect_ratio=decrease[fg_scaled];"
        "[bg_blurred][fg_scaled]overlay=(W-w)/2:(H-h)/2,fps=25"
    )
    ffmpeg_cmd = [_ffmpeg_path, '-y', '-loop', '1',
                 '-i', os.fspath(file), '-c:v', 'libx264', '-t', str(song_duration),
                 '-preset', 'medium', '-tune', 'stillimage',
                 '-b:v', f'{target_bitrate_kbps}k',
                 '-vf', complex_filter,
                 '-pix_fmt', 'yuv420p',
                 '-an', os.fspath(list_in_dir / output_mp4_file_name)]
    subprocess.run(ffmpeg_cmd)


def create_in_game_loading_picture(files_jpg, list_in_dir, png_in_game_file_name):
    file = files_jpg[0]
    ffmpeg_cmd = [_ffmpeg_path, '-i', os.fspath(file), '-vf',
                 'scale=512:512:force_original_aspect_ratio=increase,crop=512:512',
                 os.fspath(list_in_dir / png_in_game_file_name)]
    subprocess.run(ffmpeg_cmd)
    logger.info('created : ' + png_in_game_file_name)


def create_cover_long(files_jpg, list_in_dir, png_long_file_name):
    file = files_jpg[0]
    ffmpeg_cmd = [_ffmpeg_path, '-i', os.fspath(file), '-vf',
                 'scale=191:396:force_original_aspect_ratio=increase,crop=191:396',
                 os.fspath(list_in_dir / png_long_file_name)]
    subprocess.run(ffmpeg_cmd)
    logger.info('created : ' + png_long_file_name)


def create_cover(files_jpg, list_in_dir, png_file_name):
    file = files_jpg[0]
    ffmpeg_cmd = [_ffmpeg_path, '-i', os.fspath(file), '-vf',
                 'scale=256:256:force_original_aspect_ratio=increase,crop=256:256',
                  os.fspath(list_in_dir / png_file_name)]
    subprocess.run(ffmpeg_cmd)
    logger.info('created : ' + png_file_name)


def create_audio_preview(files_avi, files_mp3, list_in_dir, ogg_preview_file_name, txt_data):
    if files_mp3:
        file = files_mp3[0]
    else:
        file = files_avi[0]
    preview_start_time = 60
    preview_duration_time = 30
    if 'MEDLEYSTARTBEAT' in txt_data and 'MEDLEYENDBEAT' in txt_data:
        preview_start_beat = int(txt_data['MEDLEYSTARTBEAT'])
        preview_end_beat = int(txt_data['MEDLEYENDBEAT'])
        bpm = float(txt_data["BPM"].replace(',', '.'))
        gap = float(txt_data["GAP"].replace(',', '.')) / 1000
        preview_start_time = (preview_start_beat * 60 / bpm / 4) + gap
        preview_duration_time = ((preview_end_beat - preview_start_beat) * 60 / bpm / 4)
    elif 'PREVIEWSTART' in txt_data:
        preview_start_time = float(txt_data['PREVIEWSTART'].replace(',', '.'))
    # a song whose preview is longer than 30s never starts in Let's Sing
    preview_duration_time = min(preview_duration_time, PREVIEW_MAX_DURATION)
    ffmpeg_cmd = [_ffmpeg_path, '-ss', str(preview_start_time), '-i', os.fspath(file),
                 '-vn', '-c:a', 'libvorbis', '-map_metadata', '-1',
                 '-t', str(preview_duration_time), '-ar', '48000',
                 '-af', 'loudnorm=I=-16:LRA=11:TP=-1.5',
                 os.fspath(list_in_dir / ogg_preview_file_name)]
    subprocess.run(ffmpeg_cmd)
    logger.info('created : ' + ogg_preview_file_name)


def create_audio(files_avi, files_mp3, list_in_dir, ogg_file_name, video_gap):
    if files_mp3:
        file = files_mp3[0]
    else:
        file = files_avi[0]
    filter_cmd = ''
    if video_gap < 0:
        # Negative gap: trim the beginning of the audio
        # Remove the first |video_gap| seconds
        filter_cmd = f'atrim=start={abs(video_gap)},'
    elif video_gap > 0:
        # Positive gap: add silence to the beginning
        # Insert video_gap seconds of silence before the audio
        filter_cmd = f'adelay={int(video_gap * 1000)}|{int(video_gap * 1000)},'
    filter_cmd += 'loudnorm=I=-16:LRA=11:TP=-1.5'
    ffmpeg_cmd = [_ffmpeg_path, '-i', os.fspath(file), '-vn', '-c:a', 'libvorbis',
                 '-map_metadata', '-1', '-ar', '48000',
                 '-af', filter_cmd,
                 os.fspath(list_in_dir / ogg_file_name)]
    subprocess.run(ffmpeg_cmd)
    logger.info('created : ' + ogg_file_name)


def create_video(file, list_in_dir, output_video_file_name, target_bitrate_kbps, pad_seconds=0.0):
    video_filter = 'scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,fps=25'
    if pad_seconds > 0:
        # retail videos last exactly as long as the audio, otherwise the song stops with the video
        video_filter += ',tpad=stop_mode=clone:stop_duration={0:.3f}'.format(pad_seconds)
    # First pass to analyze video
    ffmpeg_cmd = [_ffmpeg_path, '-y', '-i', os.fspath(file),
                 '-c:v', 'libx264', '-preset', 'medium', '-b:v', f'{target_bitrate_kbps}k',
                 '-pass', '1', '-an', '-profile:v', 'main', '-vf', video_filter,
                 '-f', 'null', os.devnull]
    subprocess.run(ffmpeg_cmd)
    # Second pass to create final file
    ffmpeg_cmd = [_ffmpeg_path, '-y', '-i', os.fspath(file),
                 '-c:v', 'libx264', '-preset', 'medium', '-b:v', f'{target_bitrate_kbps}k',
                 '-pass', '2', '-an', '-profile:v', 'main', '-pix_fmt', 'yuv420p',
                 '-movflags', '+faststart', '-vf', video_filter,
                  os.fspath(list_in_dir / output_video_file_name)]
    subprocess.run(ffmpeg_cmd)
    logger.info('created : ' + output_video_file_name)
    # Clean up FFmpeg passlog files
    for log_file in Path('.').glob('ffmpeg2pass*'):
        os.remove(log_file)


def _bink_input(kind, file, temp_dir):
    """Clip handed to binkc, in a temporary folder with plain names (special characters and
    spaces in the paths open its syntax window). Some RAD builds open only one of the formats."""
    video_filter = 'scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,fps=25'
    if kind == 'mp4':
        path = os.path.join(temp_dir, 'input.mp4')
        shutil.copy2(file, path)
        return path
    if kind == 'mjpeg':
        path = os.path.join(temp_dir, 'input.avi')
        ffmpeg_cmd = [_ffmpeg_path, '-y', '-i', file, '-c:v', 'mjpeg', '-q:v', '2', '-an', '-vf', video_filter, path]
    else:  # x264 avi without B-frames: the intermediate the linux fork feeds to binkc
        path = os.path.join(temp_dir, 'input_x264.avi')
        ffmpeg_cmd = [_ffmpeg_path, '-y', '-i', file, '-c:v', 'libx264', '-preset', 'veryfast', '-bf', '0',
                      '-crf', '12', '-an', '-vf', video_filter, path]
    subprocess.run(ffmpeg_cmd, capture_output=True, text=True)
    return path if os.path.exists(path) else None


def create_video_bink(file, list_in_dir, output_video_file_name, compression_percentage,
                      duration=None, max_size_mb=None):
    global _bink_switch_set
    if not _rad_path:
        logger.error("RAD Video Tools path not configured - cannot create .bk2 video")
        return False
    with tempfile.TemporaryDirectory() as temp_dir:
        temp_out = os.path.join(temp_dir, 'output.bk2')
        if duration and max_size_mb:
            # binkc data rate: 1000 and up is bytes per second, below is a % of the input
            rate_switch = '/D' + str(max(1000, int(max_size_mb * 1024 * 1024 / duration)))
        else:
            rate_switch = '/D' + str(compression_percentage or 100)
        switch_sets = list(BINK_SWITCH_SETS)
        if _bink_switch_set in switch_sets:
            switch_sets.remove(_bink_switch_set)
            switch_sets.insert(0, _bink_switch_set)
        for kind in ('mjpeg', 'mp4', 'x264'):
            temp_in = _bink_input(kind, file, temp_dir)
            if not temp_in:
                logger.warning(f"could not prepare the {kind} binkc input for {output_video_file_name}")
                continue
            for switch_set in switch_sets:
                switches = [switch.replace('{rate}', rate_switch) for switch in switch_set]
                bink_args = [_rad_path, 'binkc', temp_in, temp_out, *switches]
                logger.info(f"Converting video {file} to {output_video_file_name} with args: {bink_args}")
                try:
                    result = subprocess.run(bink_args, capture_output=True, text=True, timeout=1800)
                except subprocess.TimeoutExpired:
                    logger.error(f"binkc timed out creating {output_video_file_name}")
                    return False
                size = os.path.getsize(temp_out) if os.path.exists(temp_out) else 0
                if size >= MIN_VALID_BK2_BYTES:
                    shutil.copy2(temp_out, os.fspath(list_in_dir / output_video_file_name))
                    if _bink_switch_set != switch_set:
                        logger.info(f"binkc accepted the switches: {' '.join(switches)}")
                    _bink_switch_set = switch_set
                    return True
                details = ' | '.join(line.strip() for line in ((result.stdout or '') + (result.stderr or '')).splitlines()
                                     if line.strip())[-500:]
                logger.warning(f"binkc made no video from the {kind} input with {' '.join(switches)} "
                               f"(exit {result.returncode}, {size} bytes)" + (f": {details}" if details else ""))
                if os.path.exists(temp_out):
                    os.remove(temp_out)
                if result.returncode != 8005:
                    break  # only a rejected command line is worth another switch set
            if os.path.exists(temp_out):
                os.remove(temp_out)
    logger.error(f"binkc did not create {output_video_file_name}")
    return False


def match_genre(txt_data):
    genre_raw = txt_data.get('GENRE', '').lower()
    for g in MUSIC_GENRE_LIST:
        if g.lower() in genre_raw:
            return g
    if 'hip' in genre_raw and 'hop' in genre_raw:
        return 'Rap'
    return 'Pop'


def _modern_genre(genre):
    """Let's Sing 2024+ json has no Rap genre: the retail files call it HipHop."""
    return 'HipHop' if genre == 'Rap' else genre


def _song_year(year):
    """Retail rows and the meta xml expect a plain year; txt files carry anything."""
    match = re.search(r'\d{4}', str(year))
    return match.group(0) if match else '2000'


def _song_bpm(txt_data):
    """The json BPM field is a number when the txt carries one, empty otherwise."""
    raw = str(txt_data.get('BPM', '') or '').replace(',', '.').strip()
    try:
        bpm = float(raw)
    except ValueError:
        return ""
    return int(bpm) if bpm.is_integer() else round(bpm, 2)


def _existing_dlc_song_ids(cfg):
    """Ids already listed by the DLC files kept with 'Include the songs from the DLC'."""
    if not bool(cfg.conversion_tweaks.dlc_songs.include):
        return set()
    ids = set()
    name_txt_path = str(cfg.conversion_tweaks.dlc_songs.name_txt_path) if not _is_blank(cfg.conversion_tweaks.dlc_songs.name_txt_path) else None
    if name_txt_path and os.path.exists(name_txt_path):
        with open(name_txt_path, 'r', encoding='utf-8', errors='ignore') as f:
            ids.update(line.strip() for line in f if line.strip())
    tsv_path = str(cfg.conversion_tweaks.dlc_songs.songs_dlc_tsv_path) if not _is_blank(cfg.conversion_tweaks.dlc_songs.songs_dlc_tsv_path) else None
    if tsv_path and os.path.exists(tsv_path):
        with open(tsv_path, 'r', newline='', encoding='utf-8', errors='ignore') as f:
            for row in csv.DictReader(f, delimiter='\t'):
                if row.get('ID'):
                    ids.add(row['ID'].strip())
    json_path = str(cfg.conversion_tweaks.dlc_songs.songs_json_path) if not _is_blank(cfg.conversion_tweaks.dlc_songs.songs_json_path) else None
    if json_path and os.path.exists(json_path):
        try:
            with open(json_path, 'r', encoding='utf-8-sig') as f:
                data = json.load(f)
            ids.update(str(song['id']).strip() for song in data.get('songs', []) if song.get('id'))
        except (ValueError, KeyError, TypeError):
            pass
    return ids


def _existing_output_song_ids(dlc_id: str, output_format: str, dlc_json_name: str) -> set:
    """Ids already in the output folder: with the incremental tweak those songs are not converted again."""
    romfs_dir = os.path.join(_output_dir, dlc_id, 'romfs')
    ids = set()
    if output_format == JSON_FORMAT and dlc_json_name:
        json_path = os.path.join(romfs_dir, dlc_json_name + '.json')
        if os.path.exists(json_path):
            try:
                with open(json_path, 'r', encoding='utf-8-sig') as f:
                    ids.update(str(song['id']) for song in json.load(f).get('songs', []) if song.get('id'))
            except (ValueError, KeyError, TypeError):
                pass
    elif output_format == XML_FORMAT:
        name_txt = os.path.join(romfs_dir, NAME_TXT_FILE)
        if os.path.exists(name_txt):
            with open(name_txt, 'r', encoding='utf-8', errors='ignore') as f:
                ids.update(line.strip() for line in f if line.strip())
    return ids


def _source_files(candidates, name_id):
    """Source files for the conversion, originals first: the converted files live in the same
    song folder with the song id as name and must not be taken for sources."""
    generated = {name_id + '.ogg', name_id + '_preview.ogg', name_id + '_instru.ogg',
                 name_id + '.mp4', name_id + '_cover.mp4', name_id + '.bk2',
                 name_id + '.png', name_id + '_long.png', name_id + '_InGameLoading.png',
                 name_id + '_Result.png', name_id + '_duet.png'}
    originals = sorted((f for f in candidates if f.name not in generated), key=lambda p: p.name.lower())
    return originals or sorted(candidates, key=lambda p: p.name.lower())


def _sorted_txt_files(list_in_dir):
    """Alphabetical order with the '[MULTI]' duet txt last: files_txt[-1] is the one converted."""
    txt_files = [x for x in list_in_dir.iterdir() if x.suffix.lower() == SupportedFormats.TXT_EXTENSIONS]
    return sorted(txt_files, key=lambda p: (any(tag in p.name.lower() for tag in ('[multi]', '[duet]')),
                                            p.name.lower()))


def handle_xml_or_json(dlc_id, core_id, json_file_name, list_in_dir, txt_data,
                       name_id, output_format, xml_file_name, cfg):
    title = txt_data.get('TITLE', 'title')
    artist = txt_data.get('ARTIST', 'artist')
    year = txt_data.get('YEAR', '2000')
    genre = match_genre(txt_data)

    if output_format == XML_FORMAT:
        uid = add_data_to_songsdlc_tsv(core_id, artist, name_id, title, year, cfg)
        create_meta_xml(uid, artist, genre, list_in_dir, name_id, title, xml_file_name, year)
    elif output_format == JSON_FORMAT:
        song_data = {
            "id": name_id,
            "artist": artist,
            "title": title,
            "gender": "Both",
            # the retail 2025 json has no language (it lives in the vxla language layer); the key
            # with a known value is kept because the Switch parser crashed on songs without it
            "language": "English",
            "year": int(_song_year(year)),
            "timeless": "",
            "genre": _modern_genre(genre),
            "theme": "Love, Deep, Party",
            "difficulty": "VeryEasy",
            "coopfriendly": "Coop",
            "bpm": _song_bpm(txt_data)
        }
        add_song_to_json(dlc_id, json_file_name, song_data, cfg)


def create_meta_xml(uid, artist, genre, list_in_dir, name_id, title, xml_file_name, year):
    root = Et.Element("DLCSong")
    root.set("xmlns:xsi", "http://www.w3.org/2001/XMLSchema-instance")
    root.set("xmlns:xsd", "http://www.w3.org/2001/XMLSchema")
    Et.SubElement(root, "Genre").text = genre
    Et.SubElement(root, "Id").text = name_id
    Et.SubElement(root, "Uid").text = str(uid)
    Et.SubElement(root, "Artist").text = artist
    Et.SubElement(root, "Title").text = title
    Et.SubElement(root, "Year").text = _song_year(year)
    Et.SubElement(root, "Ratio").text = "Ratio_16_9"
    Et.SubElement(root, "Difficulty").text = "Difficulty0"
    Et.SubElement(root, "Feat")
    Et.SubElement(root, "Line1").text = artist
    Et.SubElement(root, "Line2")
    xmlstr = minidom.parseString(Et.tostring(root)).toprettyxml(
        encoding="utf-8", indent="   ").decode('utf-8')
    xmlbin = xmlstr.replace('\n', '\r\n').encode('utf-8-sig')
    with open(os.fspath(list_in_dir / xml_file_name), "wb") as f:
        f.write(xmlbin)


def add_song_to_json(dlc_id, json_file_name, song_data, cfg):
    include_dlc = bool(cfg.conversion_tweaks.dlc_songs.include)
    source_json = str(cfg.conversion_tweaks.dlc_songs.songs_json_path) if not _is_blank(cfg.conversion_tweaks.dlc_songs.songs_json_path) else None

    dlc_romfs_dir = os.path.join(_output_dir, dlc_id, 'romfs')
    os.makedirs(dlc_romfs_dir, exist_ok=True)
    dest_json_file = os.path.join(dlc_romfs_dir, json_file_name)

    if os.path.exists(dest_json_file):
        with open(dest_json_file, 'r', encoding='utf-8-sig') as f:
            data = json.load(f)
    else:
        if include_dlc and source_json and os.path.exists(source_json):
            shutil.copy2(source_json, dest_json_file)
            _prepare_writable(dest_json_file)
            with open(dest_json_file, 'r', encoding='utf-8-sig') as f:
                data = json.load(f)
        else:
            data = {"name": json_file_name.split('_')[1].split('.')[0].capitalize(), "songs": []}

    data['songs'] = [song for song in data['songs'] if song.get('id') != song_data['id']]
    data['songs'].append(song_data)
    with _open_with_retry(dest_json_file, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=4)


def add_data_to_songsdlc_tsv(core_id, artist, name_id, title, year, cfg):
    core_assets_dir = os.path.join(_output_dir, core_id, 'romfs/Data/StreamingAssets')
    os.makedirs(core_assets_dir, exist_ok=True)
    dest_songs_dlc = os.path.join(core_assets_dir, SONG_DLC_FILE)

    if not os.path.exists(dest_songs_dlc):
        include_dlc = bool(cfg.conversion_tweaks.dlc_songs.include)
        source_tsv = str(cfg.conversion_tweaks.dlc_songs.songs_dlc_tsv_path) if not _is_blank(
            cfg.conversion_tweaks.dlc_songs.songs_dlc_tsv_path) else None

        if include_dlc and source_tsv and os.path.exists(source_tsv):
            shutil.copy2(source_tsv, dest_songs_dlc)
            _prepare_writable(dest_songs_dlc)
        else:
            with open(dest_songs_dlc, 'w') as outfile:
                outfile.write("ENABLED\tUID\tID\tARTIST\tTITLE\tYEAR\tDIFFICULTY\tSKU_INT\tSKU_FR\tSKU_SPA\tSKU_GER"
                              "\tDLC_INDEX\tVIDEO_RATIO\tGENRE_POP_UNLOCKED\tGENRE_RAP\tGENRE_BALLAD\tGENRE_ROCK"
                              "\tGENRE_HAPPY_UNLOCKED\tGENRE_FIESTA\tGENRE_LOVE\tGENRE_SAD\tGENRE_OLD_UNLOCKED"
                              "\tGENRE_2000\tGENRE_RECENT\tGENRE_RANDOM_UNLOCKED"
                              "\tGENRE_VO\tGENRE_WOMEN\tGENRE_ENGLISH\tGENRE_MEN\n")

    with open(dest_songs_dlc, 'r', newline='') as f:
        reader = csv.DictReader(f, delimiter='\t')
        columns = list(reader.fieldnames)
        rows = list(reader)

    if not rows:
        uid = 200
        new_row = {col: '' for col in columns}  # fill all columns with ''
        new_row['ENABLED'] = 'x'
        new_row['UID'] = str(uid)
        new_row['ID'] = name_id
        new_row['ARTIST'] = artist
        new_row['TITLE'] = title
        new_row['YEAR'] = _song_year(year)
        new_row['DIFFICULTY'] = '0'
        new_row['SKU_INT'] = 'x'
        new_row['SKU_FR'] = 'x'
        new_row['SKU_SPA'] = 'x'
        new_row['SKU_GER'] = 'x'
        new_row['DLC_INDEX'] = '1'
        new_row['VIDEO_RATIO'] = 'RATIO_16_9'
        new_row['GENRE_RANDOM_UNLOCKED'] = 'x'
        new_row['GENRE_ENGLISH'] = 'x'
        rows.append(new_row)
    else:
        # 147 (next free in the table) makes the song disappear from the menu, 200 works.
        highest_uid = max(int(r['UID']) for r in rows)
        uid = 200 if highest_uid < 200 else highest_uid + 1

        new_row = dict(rows[-1])
        new_row['ENABLED'] = 'x'
        new_row['UID'] = str(uid)
        new_row['ID'] = name_id
        new_row['ARTIST'] = artist
        new_row['TITLE'] = title
        new_row['YEAR'] = _song_year(year)
        rows.append(new_row)

    with _open_with_retry(dest_songs_dlc, 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=columns, delimiter='\t',
                                lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)

    return uid


def add_data_to_name_txt(dlc_id, name_id, output_format, dlc_json_name, cfg):
    include_dlc = bool(cfg.conversion_tweaks.dlc_songs.include)
    source_name_txt = str(cfg.conversion_tweaks.dlc_songs.name_txt_path) if not _is_blank(cfg.conversion_tweaks.dlc_songs.name_txt_path) else None

    dlc_romfs_dir = os.path.join(_output_dir, dlc_id, 'romfs')
    os.makedirs(dlc_romfs_dir, exist_ok=True)
    dest_name_txt = os.path.join(dlc_romfs_dir, NAME_TXT_FILE)

    if not os.path.exists(dest_name_txt):
        if include_dlc and source_name_txt and os.path.exists(source_name_txt):
            shutil.copy2(source_name_txt, dest_name_txt)
            _prepare_writable(dest_name_txt)
        else:
            if output_format == XML_FORMAT:
                open(dest_name_txt, 'w').close()
            elif output_format == JSON_FORMAT:
                with open(dest_name_txt, 'w') as outfile:
                    outfile.write(dlc_json_name + '\n')
    # Append song ID for XML format
    if output_format == XML_FORMAT:
        with open(dest_name_txt, 'r', encoding='utf-8', errors='ignore') as f:
            if any(line.strip() == name_id for line in f):
                return
        _append_line(dest_name_txt, name_id)


def _append_line(path: str, line: str) -> None:
    """Appends a line, adding the missing newline when the file does not end with one."""
    needs_newline = False
    if os.path.exists(path) and os.path.getsize(path) > 0:
        with open(path, 'rb') as f:
            f.seek(-1, os.SEEK_END)
            needs_newline = f.read(1) not in (b'\n', b'\r')
    with _open_with_retry(path, 'a') as outfile:
        if needs_newline:
            outfile.write('\n')
        outfile.write(line + '\n')


def get_required_files(name_id: str, output_format: str, song_dir: Path) -> list:
    files = [
        song_dir / (name_id + '.ogg'),
        song_dir / (name_id + '_preview.ogg'),
        song_dir / (name_id + '.png'),
        song_dir / (name_id + '.vxla')
    ]
    if output_format == XML_FORMAT:
        files.append(song_dir / (name_id + '_instru.ogg'))
        files.append(song_dir / (name_id + '.mp4'))
        files.append(song_dir / (name_id + '_InGameLoading.png'))
        files.append(song_dir / (name_id + '_long.png'))
        # the game loads the duet chart in duet mode, a song without it makes the game crash
        files.append(song_dir / (name_id + '_duet.vxla'))
        files.append(song_dir / (name_id + '_duet.png'))
    elif output_format == JSON_FORMAT:
        files.append(song_dir / (name_id + '.bk2'))
        # same as the duet chart in 2022/2023: the feat chart is what duet mode loads
        files.append(song_dir / (name_id + '_feat.vxla'))
    return files


def validate_converted_files(required: list) -> list:
    missing = []
    for file_path in required:
        if not file_path.exists():
            missing.append(f"{file_path.name}")
    return missing


def convert_files(dirs_to_convert, cfg, stop_event=None, progress_callback=None):
    dlc_id = str(cfg.dlc.id)
    core_id = str(cfg.core.id) if cfg.core.id else None
    output_format = get_output_format(cfg)
    dlc_json_name = str(cfg.dlc.json_name) if cfg.dlc.json_name else None
    target_size_mb = float(cfg.conversion_tweaks.max_video_size or 50)
    pitch_correction_method = str(cfg.conversion_tweaks.pitch_correction or FAST).lower()
    ignore_medley = bool(cfg.conversion_tweaks.no_medley)
    ignore_video = bool(cfg.conversion_tweaks.still_video)
    # Map output_format to UltrastarToSingit OLD/NEW constants
    vxla_output_type = UltrastarToSingit.JSON if output_format == JSON_FORMAT else UltrastarToSingit.XML

    json_file_name = (dlc_json_name + '.json') if dlc_json_name else None
    total_song_count = len(dirs_to_convert)
    seen_song_ids = _existing_dlc_song_ids(cfg)
    done_ids = _existing_output_song_ids(dlc_id, output_format, dlc_json_name) \
        if bool(cfg.conversion_tweaks.incremental) else set()

    for song_index, dir_long_name in enumerate(dirs_to_convert):
        if stop_event and stop_event.is_set():
            logger.info("Conversion stopped by user.")
            break
        try:
            if ' - ' not in dir_long_name:
                if progress_callback:
                    progress_callback(song_index + 1, total_song_count)
                continue

            name_id = construct_name_id_from_directory_name(dir_long_name)
            logger.info(name_id)
            if name_id in done_ids:
                logger.info(f"Skipping '{dir_long_name}': '{name_id}' is already in the output folder")
                if progress_callback:
                    progress_callback(song_index + 1, total_song_count)
                continue
            if name_id in seen_song_ids:
                logger.error(f"Skipping '{dir_long_name}': song id '{name_id}' is already used by another song")
                if progress_callback:
                    progress_callback(song_index + 1, total_song_count)
                continue

            list_in_dir = Path(_input_dir) / dir_long_name
            files_all = [os.fspath(x.name) for x in list_in_dir.iterdir()]
            files_txt = _sorted_txt_files(list_in_dir)
            files_avi = _source_files([x for x in list_in_dir.iterdir()
                                       if x.suffix.lower() in SupportedFormats.VIDEO_EXTENSIONS], name_id)
            files_mp3 = _source_files([x for x in list_in_dir.iterdir()
                                       if x.suffix.lower() in SupportedFormats.AUDIO_EXTENSIONS], name_id)
            files_jpg = _source_files([x for x in list_in_dir.iterdir()
                                       if x.suffix.lower() in SupportedFormats.IMAGE_EXTENSIONS], name_id)

            output_video_file_name = name_id + '.mp4' if output_format == XML_FORMAT else name_id + '.bk2'
            png_file_name = name_id + '.png'
            png_in_game_file_name = name_id + '_InGameLoading.png'
            png_long_file_name = name_id + '_long.png'
            png_result_file_name = name_id + '_Result.png'
            vxla_file_name = name_id + '.vxla'
            ogg_file_name = name_id + '.ogg'
            ogg_preview_file_name = name_id + '_preview.ogg'
            ogg_instru_file_name = name_id + '_instru.ogg'
            xml_file_name = name_id + '_meta.xml'

            # Getting info from the text file
            if not files_txt:
                logger.warning('No ultrastar text file found for ' + dir_long_name + ', skipping')
                if progress_callback:
                    progress_callback(song_index + 1, total_song_count)
                continue

            # some songs also have a duet txt file containing '[MULTI]' in its name, alphabetically we want the last one
            txt_data = UltrastarToSingit.parse_file(files_txt[-1])
            if str(txt_data.get('RELATIVE', '')).strip().lower() in ('yes', 'true', '1'):
                # relative beats need a different time base, converting them would ship an out-of-sync song
                logger.error(f"Skipping '{dir_long_name}': #RELATIVE:yes files are not supported")
                if progress_callback:
                    progress_callback(song_index + 1, total_song_count)
                continue
            video_gap = 0
            if 'VIDEOGAP' in txt_data:
                # how many seconds the song is out of sync with the video
                #  positive - video starts before the song
                #  negative - video starts after the song
                video_gap = float(txt_data['VIDEOGAP'].replace(',', '.'))

            if files_avi and not ignore_video:
                file = files_avi[0]
                duration = get_duration(os.fspath(file))
                original_size_bytes = file.stat().st_size
                original_size_mb = original_size_bytes / (1024 * 1024)
                target_bitrate_kbps = int((original_size_mb * 8192) / duration)

                if output_video_file_name not in files_all:
                    if output_format == XML_FORMAT:
                        if original_size_mb > target_size_mb:
                            target_bitrate_kbps = int((target_size_mb * 8192) / duration)
                        create_video(file, list_in_dir, output_video_file_name, target_bitrate_kbps,
                                     pad_seconds=max(0.0, video_gap))
                    elif output_format == JSON_FORMAT:
                        logger.info(str(file))
                        temp_mp4_name = name_id + '.mp4'
                        temp_mp4_file = list_in_dir / temp_mp4_name
                        if file.suffix.lower() in ('.avi', '.divx', '.mp4', '.flv', '.mkv', '.webm',
                                                   '.mpeg', '.mpg', '.m4v', '.mov'):
                            if not temp_mp4_file.exists():
                                create_video(file, list_in_dir, temp_mp4_name, target_bitrate_kbps)

                            temp_size_bytes = temp_mp4_file.stat().st_size
                            temp_size_mb = temp_size_bytes / (1024 * 1024)
                            if temp_size_mb <= target_size_mb:
                                compression_percentage = 100
                            else:
                                percentage = (target_size_mb / temp_size_mb) * 100
                                compression_percentage = max(1, min(200, int(round(percentage))))

                            create_video_bink(os.fspath(temp_mp4_file), list_in_dir, output_video_file_name,
                                              compression_percentage, duration=duration, max_size_mb=target_size_mb)

            if ogg_file_name not in files_all:
                create_audio(files_avi, files_mp3, list_in_dir, ogg_file_name, video_gap)

            # Let's Sing 2022/2023 load both <id>.ogg and <id>_instru.ogg. When a song is
            # replaced the original instrumental stays in the DLC; when it is added there is
            # none, and the preview stays silent and the song aborts right after starting.
            if output_format == XML_FORMAT and not os.path.exists(os.fspath(list_in_dir / ogg_instru_file_name)):
                shutil.copy2(os.fspath(list_in_dir / ogg_file_name), os.fspath(list_in_dir / ogg_instru_file_name))
                logger.info('created : ' + ogg_instru_file_name)

            if ogg_preview_file_name not in files_all:
                create_audio_preview(files_avi, files_mp3, list_in_dir, ogg_preview_file_name, txt_data)

            if files_jpg and png_file_name not in files_all:
                create_cover(files_jpg, list_in_dir, png_file_name)

            if files_jpg and png_long_file_name not in files_all:
                create_cover_long(files_jpg, list_in_dir, png_long_file_name)

            if files_jpg and png_in_game_file_name not in files_all:
                create_in_game_loading_picture(files_jpg, list_in_dir, png_in_game_file_name)

            song_duration = get_duration(os.fspath(list_in_dir / ogg_file_name))

            if not files_avi or ignore_video or not os.path.exists(os.path.join(list_in_dir / output_video_file_name)):
                # If no video file was present in the song's directory, or if "RAD" Video Tools failed to convert it,
                # create a still image video from the cover image
                output_video_file_name_mp4 = name_id + '_cover.mp4'
                if not os.path.exists(list_in_dir / output_video_file_name_mp4):
                    create_still_video_from_cover_image(files_jpg, files_txt, list_in_dir, output_video_file_name_mp4, song_duration, txt_data)
                else:
                    logger.info(f"Static video already exists, skipping generation: {output_video_file_name_mp4}")

                if output_format == JSON_FORMAT:
                    if not os.path.exists(list_in_dir / output_video_file_name):
                        create_video_bink(os.fspath(list_in_dir / output_video_file_name_mp4), list_in_dir, output_video_file_name,
                                          100, duration=song_duration, max_size_mb=target_size_mb)
                elif output_format == XML_FORMAT:
                    if ignore_video or not os.path.exists(list_in_dir / output_video_file_name):
                        shutil.copy2(list_in_dir / output_video_file_name_mp4, list_in_dir / output_video_file_name)

            # generating vxla file
            if pitch_correction_method == SLOW:
                pitch_corr = PitchAnalyzer.get_pitch_correction_suggestion_slow(txt_data, os.fspath(list_in_dir / ogg_file_name),
                                                                                min_pitch=PITCH_MIN, max_pitch=PITCH_MAX)
            else:
                pitch_corr = PitchAnalyzer.get_pitch_correction_suggestion_fast(txt_data, min_pitch=PITCH_MIN, max_pitch=PITCH_MAX)
            sing_it = UltrastarToSingit.main(files_txt[-1], song_duration, pitch_corr, s=name_id, directory=list_in_dir, output_type=vxla_output_type, ignore_medley=ignore_medley)

            # UltraStar duets split notes with P1/P2 markers and need their own chart: _duet.vxla
            # (2022/2023, also needs the duet cover) or _feat.vxla (2024+, Songs/vxla_feat)
            duet_vxla_name = name_id + '_duet.vxla'
            duet_png_name = name_id + '_duet.png'
            feat_vxla_name = name_id + '_feat.vxla'
            duet_generated = False
            feat_generated = False
            # a real duet needs notes for both players, otherwise both singers take the whole song
            split = bool(sing_it and sing_it.get("is_duet")) and any(n.get("player", 0) in (2, 3) for n in sing_it["notes"])
            if sing_it and sing_it.get("is_duet") and not split:
                logger.warning(f"'{dir_long_name}': P1/P2 markers found but only one singer has notes, splitting the song automatically")
            if output_format == XML_FORMAT:
                if sing_it and UltrastarToSingit.write_duet_vxla_file(sing_it, duet_vxla_name, os.fspath(list_in_dir), auto_duet_for_solo=True):
                    shutil.copy2(os.fspath(list_in_dir / png_file_name), os.fspath(list_in_dir / duet_png_name))
                    duet_generated = True
                    logger.info(f'created : {duet_vxla_name} ({"P1/P2 split" if split else "chorus together, blocks alternating"}) + {duet_png_name}')
            elif sing_it and UltrastarToSingit.write_feat_vxla_file(sing_it, feat_vxla_name, os.fspath(list_in_dir),
                                                                    auto_duet_for_solo=True, song_duration=song_duration):
                feat_generated = True
                logger.info(f'created : {feat_vxla_name} ({"P1/P2 split" if split else "chorus together, blocks alternating"})')

            # Validate that all required converted files were created successfully
            required = get_required_files(name_id, output_format, list_in_dir)
            missing = validate_converted_files(required)
            if missing:
                logger.error(f"Skipping '{dir_long_name}': missing converted files: {', '.join(missing)}")
                if progress_callback:
                    progress_callback(song_index + 1, total_song_count)
                continue

            # creating the folder structure if not already present
            base_dlc_dir = os.path.join(_output_dir, dlc_id)
            os.makedirs(os.path.join(base_dlc_dir, 'romfs/Songs/audio'), exist_ok=True)
            os.makedirs(os.path.join(base_dlc_dir, 'romfs/Songs/audio_preview'), exist_ok=True)
            os.makedirs(os.path.join(base_dlc_dir, 'romfs/Songs/covers'), exist_ok=True)
            os.makedirs(os.path.join(base_dlc_dir, 'romfs/Songs/videos'), exist_ok=True)
            os.makedirs(os.path.join(base_dlc_dir, 'romfs/Songs/vxla'), exist_ok=True)

            # placing all files into the correct folders
            shutil.copy2(os.fspath(list_in_dir / ogg_file_name), os.path.join(base_dlc_dir, 'romfs/Songs/audio'))
            shutil.copy2(os.fspath(list_in_dir / ogg_preview_file_name), os.path.join(base_dlc_dir, 'romfs/Songs/audio_preview'))
            if output_format == XML_FORMAT:
                shutil.copy2(os.fspath(list_in_dir / ogg_instru_file_name), os.path.join(base_dlc_dir, 'romfs/Songs/audio'))
            shutil.copy2(os.fspath(list_in_dir / png_file_name), os.path.join(base_dlc_dir, 'romfs/Songs/covers'))
            shutil.copy2(os.fspath(list_in_dir / vxla_file_name), os.path.join(base_dlc_dir, 'romfs/Songs/vxla'))
            shutil.copy2(os.fspath(list_in_dir / output_video_file_name), os.path.join(base_dlc_dir, 'romfs/Songs/videos'))

            if output_format == JSON_FORMAT and feat_generated:
                os.makedirs(os.path.join(base_dlc_dir, 'romfs/Songs/vxla_feat'), exist_ok=True)
                shutil.copy2(os.fspath(list_in_dir / feat_vxla_name), os.path.join(base_dlc_dir, 'romfs/Songs/vxla_feat'))

            if output_format == XML_FORMAT:
                os.makedirs(os.path.join(base_dlc_dir, 'romfs/Songs/backgrounds/InGameLoading'), exist_ok=True)
                os.makedirs(os.path.join(base_dlc_dir, 'romfs/Songs/backgrounds/Result'), exist_ok=True)
                os.makedirs(os.path.join(base_dlc_dir, 'romfs/Songs/covers_duet'), exist_ok=True)
                os.makedirs(os.path.join(base_dlc_dir, 'romfs/Songs/covers_long'), exist_ok=True)

                shutil.copy2(os.fspath(list_in_dir / png_in_game_file_name), os.path.join(base_dlc_dir, 'romfs/Songs/backgrounds/InGameLoading'))
                shutil.copy2(os.fspath(list_in_dir / png_in_game_file_name), os.path.join(base_dlc_dir, 'romfs/Songs/backgrounds/Result', png_result_file_name))
                shutil.copy2(os.fspath(list_in_dir / png_long_file_name), os.path.join(base_dlc_dir, 'romfs/Songs/covers_long'))
                if duet_generated:
                    os.makedirs(os.path.join(base_dlc_dir, 'romfs/Songs/vxla_duet'), exist_ok=True)
                    shutil.copy2(os.fspath(list_in_dir / duet_vxla_name), os.path.join(base_dlc_dir, 'romfs/Songs/vxla_duet'))
                    shutil.copy2(os.fspath(list_in_dir / duet_png_name), os.path.join(base_dlc_dir, 'romfs/Songs/covers_duet'))

            # SongsDLC.tsv / json row and meta xml once every file is in place
            handle_xml_or_json(dlc_id, core_id, json_file_name, list_in_dir, txt_data,
                               name_id, output_format, xml_file_name, cfg)
            if output_format == XML_FORMAT:
                shutil.copy2(os.fspath(list_in_dir / xml_file_name), os.path.join(base_dlc_dir, 'romfs'))

            # name.txt goes last: a song that failed halfway must not stay listed
            add_data_to_name_txt(dlc_id, name_id, output_format, dlc_json_name, cfg)
            seen_song_ids.add(name_id)

            if progress_callback:
                progress_callback(song_index + 1, total_song_count)

        except Exception as e:
            logger.exception(f"Error with directory {dir_long_name}")
            logger.error(f"Error with directory {dir_long_name}: {e}")
            if progress_callback:
                progress_callback(song_index + 1, total_song_count)
            continue


def main(cfg=None, stop_event=None, progress_callback=None):

    if cfg is None:
        cfg = load_config()
    cfg = resolve_config(cfg)

    _init_paths(cfg)
    output_format = get_output_format(cfg)

    if not bool(cfg.conversion_tweaks.enable):
        cfg.conversion_tweaks = load_default_config().conversion_tweaks

    pitch_method = str(cfg.conversion_tweaks.pitch_correction).lower()
    ignore_medley = bool(cfg.conversion_tweaks.no_medley)
    ignore_video = bool(cfg.conversion_tweaks.still_video)

    if bool(cfg.conversion_tweaks.incremental):
        os.makedirs(_output_dir, exist_ok=True)
    elif not delete_output_folder():
        raise RuntimeError(f"Could not delete the output folder '{_output_dir}'. "
                           "Close any program using it and try again.")
    rename_folders_physically()
    dirs_to_convert = find_folders_to_convert()

    logger.info('Beginning conversion - format: ' + output_format.upper())
    if bool(cfg.conversion_tweaks.incremental):
        logger.info('MODE: keeping the songs already in the output folder (incremental)')
    logger.info('Pitch correction method: ' + pitch_method)
    if ignore_medley:
        logger.info('MODE: Ignoring Medley tags (forcing Genius/Auto detection)')
    if ignore_video:
        logger.info('MODE: Ignoring original video (forcing still image video)')
    convert_files(dirs_to_convert, cfg, stop_event=stop_event, progress_callback=progress_callback)
