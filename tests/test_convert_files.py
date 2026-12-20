"""Conversion flow tests: songs with missing files are skipped and the indexes
(name.txt / SongsDLC.tsv) never list a song whose files were not written."""
import json
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import ConvertFiles
import LetsSingUltraStarConverter
import PitchAnalyzer
from ConfigLoader import load_default_config

DLC_ID = '0100CC30149B9003'
CORE_ID = '0100CC30149B8000'
JSON_DLC_ID = '01001C101ED11004'  # Let's Sing 2025 International Hits (songs_int.json)
WORDS = ['alpha', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot', 'golf', 'hotel',
         'india', 'juliet', 'kilo', 'lima', 'mike', 'november', 'oscar', 'papa']


def write_txt(path, year='2002'):
    lines = [f'{WORDS[i % 16]} {WORDS[(i + 5) % 16]}' for i in range(8)]
    out = ['#TITLE:Test Song', '#ARTIST:Test Artist', '#BPM:120', '#GAP:0', f'#YEAR:{year}']
    beats, body = [], []
    b = 0
    for i, text in enumerate(lines):
        beats.append(b)
        for word in text.split(' '):
            body.append(f': {b} 2 1 {word}')
            b += 2
        b += 8
        body.append(f'- {b}')
    body.append('E')
    out.append(f'#MEDLEYSTARTBEAT:{beats[3]}')
    out.append(f'#MEDLEYENDBEAT:{beats[4] + 4}')
    out.extend(body)
    with open(path, 'w') as f:
        f.write('\n'.join(out) + '\n')


def write_bytes(path, data=b'cached'):
    with open(path, 'wb') as f:
        f.write(data)


def write_duet_txt(path, word='multiword'):
    out = ['#TITLE:Test Song', '#ARTIST:Test Artist', '#BPM:120', '#GAP:0', '#YEAR:2002',
           '#MEDLEYSTARTBEAT:0', '#MEDLEYENDBEAT:4',
           'P1', f': 0 2 1 {word}', ': 2 2 1 end',
           'P2', f': 4 2 1 {word}', ': 6 2 1 end', 'E']
    with open(path, 'w') as f:
        f.write('\n'.join(out) + '\n')


def make_song(input_dir, dir_name, *, audio=True, image=True, video=True, year='2002'):
    song_dir = os.path.join(input_dir, dir_name)
    os.makedirs(song_dir, exist_ok=True)
    name_id = ConvertFiles.construct_name_id_from_directory_name(dir_name)
    write_txt(os.path.join(song_dir, dir_name + '.txt'), year)
    if image:
        write_bytes(os.path.join(song_dir, dir_name + '.jpg'), b'jpg')
        for suffix in ('.png', '_InGameLoading.png', '_long.png'):
            write_bytes(os.path.join(song_dir, name_id + suffix))
    if audio:
        for suffix in ('.ogg', '_preview.ogg', '_instru.ogg'):
            write_bytes(os.path.join(song_dir, name_id + suffix))
    if video:
        for suffix in ('.mp4', '_cover.mp4'):
            write_bytes(os.path.join(song_dir, name_id + suffix))
    return name_id


class ConvertFilesTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.input_dir = os.path.join(self.tmp.name, 'in')
        self.output_dir = os.path.join(self.tmp.name, 'out')
        os.makedirs(self.input_dir)
        patches = [
            mock.patch.object(ConvertFiles, 'get_duration', lambda path: 200.0),
            mock.patch.object(ConvertFiles.PitchAnalyzer, 'get_pitch_correction_suggestion_fast', lambda *a, **k: 0),
            mock.patch.object(ConvertFiles.PitchAnalyzer, 'get_pitch_correction_suggestion_slow', lambda *a, **k: 0),
            mock.patch.object(ConvertFiles, 'create_still_video_from_cover_image', self.still_video),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def still_video(files_jpg, files_txt, list_in_dir, output_mp4_file_name, song_duration, txt_data):
        write_bytes(os.path.join(list_in_dir, output_mp4_file_name), b'still')

    def run_conversion(self, incremental=False):
        cfg = load_default_config()
        cfg.folders.input = self.input_dir
        cfg.folders.output = self.output_dir
        cfg.dlc.id = DLC_ID
        cfg.core.id = CORE_ID
        if incremental:
            cfg.conversion_tweaks.enable = True
            cfg.conversion_tweaks.incremental = True
        ConvertFiles.main(cfg)

    def name_txt_ids(self):
        path = os.path.join(self.output_dir, DLC_ID, 'romfs', 'name.txt')
        with open(path, encoding='utf-8', errors='ignore') as f:
            return [line.strip() for line in f if line.strip()]

    def tsv_rows(self):
        path = os.path.join(self.output_dir, CORE_ID, 'romfs', 'Data', 'StreamingAssets', 'SongsDLC.tsv')
        with open(path, encoding='utf-8', errors='ignore') as f:
            lines = f.read().splitlines()
        header = lines[0].split('\t')
        return [dict(zip(header, line.split('\t'))) for line in lines[1:] if line.strip()]


    def test_song_without_audio_is_skipped(self):
        make_song(self.input_dir, 'Test Artist - Good Song')
        make_song(self.input_dir, 'Test Artist - No Audio', audio=False, video=False)
        self.run_conversion()
        self.assertEqual(self.name_txt_ids(), ['TAgoodsong'])
        self.assertEqual([r['ID'] for r in self.tsv_rows()], ['TAgoodsong'])

    def test_song_without_image_is_skipped(self):
        make_song(self.input_dir, 'Test Artist - Good Song')
        make_song(self.input_dir, 'Test Artist - No Image', image=False)
        self.run_conversion()
        self.assertEqual(self.name_txt_ids(), ['TAgoodsong'])

    def test_song_without_video_gets_a_still_video(self):
        make_song(self.input_dir, 'Test Artist - No Video', video=False)
        self.run_conversion()
        self.assertEqual(self.name_txt_ids(), ['TAnovideo'])
        video = os.path.join(self.output_dir, DLC_ID, 'romfs', 'Songs', 'videos', 'TAnovideo.mp4')
        self.assertTrue(os.path.isfile(video))

    def test_weird_year_is_normalised(self):
        make_song(self.input_dir, 'Test Artist - Weird Year', year='2002-05-01')
        self.run_conversion()
        self.assertEqual(self.name_txt_ids(), ['TAweirdyear'])
        rows = self.tsv_rows()
        self.assertEqual([(r['ID'], r['YEAR']) for r in rows], [('TAweirdyear', '2002')])
        meta = os.path.join(self.output_dir, DLC_ID, 'romfs', 'TAweirdyear_meta.xml')
        with open(meta, encoding='utf-8-sig') as f:
            self.assertIn('<Year>2002</Year>', f.read())

    def test_duplicate_song_ids_are_skipped(self):
        make_song(self.input_dir, 'Test Artist - Dupe')
        make_song(self.input_dir, 'Test Artist - Dupe!')
        self.run_conversion()
        self.assertEqual(self.name_txt_ids(), ['TAdupe'])
        self.assertEqual([r['ID'] for r in self.tsv_rows()], ['TAdupe'])

    def test_indexes_only_list_songs_with_files(self):
        make_song(self.input_dir, 'Test Artist - Good Song')
        make_song(self.input_dir, 'Test Artist - No Audio', audio=False, video=False)
        make_song(self.input_dir, 'Test Artist - No Image', image=False)
        make_song(self.input_dir, 'Test Artist - No Video', video=False)
        make_song(self.input_dir, 'Test Artist - Weird Year', year='2002-05-01')
        make_song(self.input_dir, 'Test Artist - Dupe')
        make_song(self.input_dir, 'Test Artist - Dupe!')
        self.run_conversion()
        ids = self.name_txt_ids()
        rows = {r['ID']: r for r in self.tsv_rows()}
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(set(ids), set(rows))
        uids = [r['UID'] for r in rows.values()]
        self.assertEqual(len(uids), len(set(uids)))
        for song_id in ids:
            romfs = os.path.join(self.output_dir, DLC_ID, 'romfs')
            self.assertTrue(os.path.isfile(os.path.join(romfs, song_id + '_meta.xml')), song_id)
            self.assertTrue(os.path.isfile(os.path.join(romfs, 'Songs', 'vxla', song_id + '.vxla')), song_id)
            self.assertTrue(os.path.isfile(os.path.join(romfs, 'Songs', 'audio', song_id + '.ogg')), song_id)

    def test_incremental_keeps_the_converted_songs_and_adds_the_new_one(self):
        make_song(self.input_dir, 'Test Artist - First Song')
        self.run_conversion()
        make_song(self.input_dir, 'Test Artist - Second Song')
        self.run_conversion(incremental=True)
        self.assertEqual(self.name_txt_ids(), ['TAfirstsong', 'TAsecondsong'])
        self.assertEqual([r['ID'] for r in self.tsv_rows()], ['TAfirstsong', 'TAsecondsong'])

    def test_song_without_txt_still_reports_progress(self):
        make_song(self.input_dir, 'Test Artist - Good Song')
        os.makedirs(os.path.join(self.input_dir, 'Test Artist - No Txt'))
        calls = []
        cfg = load_default_config()
        cfg.folders.input = self.input_dir
        cfg.folders.output = self.output_dir
        cfg.dlc.id = DLC_ID
        cfg.core.id = CORE_ID
        ConvertFiles.main(cfg, progress_callback=lambda cur, total: calls.append((cur, total)))
        self.assertEqual(calls[-1], (2, 2))

    def test_multi_txt_is_converted_as_duet(self):
        dir_name = 'Test Artist - Multi Song'
        song_dir = os.path.join(self.input_dir, dir_name)
        os.makedirs(song_dir)
        name_id = ConvertFiles.construct_name_id_from_directory_name(dir_name)
        write_txt(os.path.join(song_dir, dir_name + '.txt'))
        write_duet_txt(os.path.join(song_dir, dir_name + ' [MULTI].txt'))
        write_bytes(os.path.join(song_dir, dir_name + '.jpg'), b'jpg')
        for suffix in ('.png', '_InGameLoading.png', '_long.png'):
            write_bytes(os.path.join(song_dir, name_id + suffix))
        for suffix in ('.ogg', '_preview.ogg', '_instru.ogg'):
            write_bytes(os.path.join(song_dir, name_id + suffix))
        for suffix in ('.mp4', '_cover.mp4'):
            write_bytes(os.path.join(song_dir, name_id + suffix))
        self.run_conversion()
        duet = os.path.join(self.output_dir, DLC_ID, 'romfs', 'Songs', 'vxla_duet', name_id + '_duet.vxla')
        self.assertTrue(os.path.isfile(duet))
        with open(duet, encoding='utf-8', errors='ignore') as f:
            text = f.read()
        self.assertIn('multiword', text)
        self.assertNotIn('alpha', text)
        root = ET.parse(duet).getroot()
        layers = {layer.get('name'): layer for layer in root.findall('IntervalLayer')}
        self.assertEqual(len(layers['notes'].findall('Interval')), 2)
        self.assertEqual(len(layers['notes2'].findall('Interval')), 2)


class JsonConversionTest(unittest.TestCase):
    """2024+ path (Let's Sing 2025): songs_XX.json and the _feat.vxla duet chart."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.input_dir = os.path.join(self.tmp.name, 'in')
        self.output_dir = os.path.join(self.tmp.name, 'out')
        os.makedirs(self.input_dir)
        patches = [
            mock.patch.object(ConvertFiles, 'get_duration', lambda path: 200.0),
            mock.patch.object(ConvertFiles.PitchAnalyzer, 'get_pitch_correction_suggestion_fast', lambda *a, **k: 0),
            mock.patch.object(ConvertFiles.PitchAnalyzer, 'get_pitch_correction_suggestion_slow', lambda *a, **k: 0),
            mock.patch.object(ConvertFiles, 'create_video_bink', self.bink),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def bink(file, list_in_dir, output_video_file_name, compression_percentage, duration=None, max_size_mb=None):
        write_bytes(os.path.join(os.fspath(list_in_dir), output_video_file_name), b'bk2')

    def run_conversion(self, incremental=False):
        cfg = load_default_config()
        cfg.folders.input = self.input_dir
        cfg.folders.output = self.output_dir
        cfg.dlc.id = JSON_DLC_ID
        cfg.core.id = ''
        cfg.dlc.json_name = ''
        if incremental:
            cfg.conversion_tweaks.enable = True
            cfg.conversion_tweaks.incremental = True
        ConvertFiles.main(cfg)

    def test_incremental_keeps_the_converted_songs_and_adds_the_new_one(self):
        first = make_song(self.input_dir, 'Test Artist - First Song')
        self.run_conversion()
        romfs = os.path.join(self.output_dir, JSON_DLC_ID, 'romfs')
        vxla = os.path.join(romfs, 'Songs', 'vxla', first + '.vxla')
        vxla_mtime = os.path.getmtime(vxla)
        second = make_song(self.input_dir, 'Test Artist - Second Song')
        self.run_conversion(incremental=True)
        with open(os.path.join(romfs, 'songs_int.json'), encoding='utf-8') as f:
            ids = [s['id'] for s in json.load(f)['songs']]
        self.assertEqual(ids, [first, second])
        self.assertEqual(os.path.getmtime(vxla), vxla_mtime)
        self.assertTrue(os.path.isfile(os.path.join(romfs, 'Songs', 'vxla', second + '.vxla')))
        self.assertTrue(os.path.isfile(os.path.join(romfs, 'Songs', 'vxla_feat', second + '_feat.vxla')))

    def test_song_gets_feat_chart_and_json_row(self):
        name_id = make_song(self.input_dir, 'Test Artist - Duet Song')
        self.run_conversion()
        romfs = os.path.join(self.output_dir, JSON_DLC_ID, 'romfs')
        self.assertTrue(os.path.isfile(os.path.join(romfs, 'Songs', 'vxla', name_id + '.vxla')))
        self.assertTrue(os.path.isfile(os.path.join(romfs, 'Songs', 'videos', name_id + '.bk2')))
        feat_path = os.path.join(romfs, 'Songs', 'vxla_feat', name_id + '_feat.vxla')
        self.assertTrue(os.path.isfile(feat_path))

        root = ET.parse(feat_path).getroot()
        self.assertEqual(root.get('version'), '3.0')
        layers = [layer.get('name') for layer in root.findall('IntervalLayer')]
        self.assertEqual(layers, ['segments', 'pages', 'lyrics', 'notes_full',
                                  'pages2', 'lyrics2', 'notes2_full', 'language'])
        for layer_name in ('notes_full', 'notes2_full'):
            layer = root.find("IntervalLayer[@name='%s']" % layer_name)
            self.assertTrue(len(layer.findall('Interval')), layer_name)

        with open(os.path.join(romfs, 'songs_int.json'), encoding='utf-8') as f:
            data = json.load(f)
        self.assertEqual(data['name'], 'Int')
        song = data['songs'][0]
        self.assertEqual(song['id'], name_id)
        self.assertEqual(song['bpm'], 120)
        self.assertEqual(song['language'], 'English')
        # retail never leaves cover empty, and the game loads this json without the key
        self.assertNotIn('cover', song)
        with open(os.path.join(romfs, 'name.txt'), encoding='utf-8') as f:
            self.assertEqual(f.read().splitlines(), ['songs_int'])

    def test_song_without_audio_is_skipped(self):
        make_song(self.input_dir, 'Test Artist - Good Song')
        make_song(self.input_dir, 'Test Artist - No Audio', audio=False, video=False)
        self.run_conversion()
        romfs = os.path.join(self.output_dir, JSON_DLC_ID, 'romfs')
        with open(os.path.join(romfs, 'songs_int.json'), encoding='utf-8') as f:
            self.assertEqual([s['id'] for s in json.load(f)['songs']], ['TAgoodsong'])
        skipped_id = ConvertFiles.construct_name_id_from_directory_name('Test Artist - No Audio')
        self.assertFalse(os.path.exists(os.path.join(romfs, 'Songs', 'vxla_feat', skipped_id + '_feat.vxla')))


class RobustnessTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_title_id_guardrail_is_anchored(self):
        self.assertTrue(ConvertFiles._is_title_id_name('0100CC30149B9003'))
        self.assertFalse(ConvertFiles._is_title_id_name('0100CC30149B9003_backup'))
        self.assertFalse(ConvertFiles._is_title_id_name('0100CC30149B9003 songs'))
        self.assertFalse(ConvertFiles._is_title_id_name('readme.txt'))
        self.assertFalse(ConvertFiles._is_title_id_name(':::::CC30149B9003'))

    def test_name_id_keeps_dashes_after_the_artist(self):
        self.assertEqual(ConvertFiles.construct_name_id_from_directory_name('Artist - Song'), 'Asong')
        self.assertEqual(ConvertFiles.construct_name_id_from_directory_name('Artist - Song - Live'), 'Asonglive')

    def test_name_id_is_plain_ascii(self):
        for name in ('Østen - Øl', 'Кино - Группа крови', '椎名林檎 - 罪と罰', "'N Sync - Bye"):
            song_id = ConvertFiles.construct_name_id_from_directory_name(name)
            self.assertRegex(song_id, r'^[A-Za-z0-9]+$', name)
        self.assertEqual(ConvertFiles.construct_name_id_from_directory_name("'N Sync - Bye"), 'Sbye')
        first = ConvertFiles.construct_name_id_from_directory_name('Кино - Группа крови')
        self.assertEqual(first, ConvertFiles.construct_name_id_from_directory_name('Кино - Группа крови'))
        self.assertTrue(first.startswith('Song'))

    def test_song_year_normalisation(self):
        self.assertEqual(ConvertFiles._song_year('2002-05-01'), '2002')
        self.assertEqual(ConvertFiles._song_year(''), '2000')
        self.assertEqual(ConvertFiles._song_year('90s'), '2000')

    def test_json_song_year_uses_normalised_year(self):
        cfg = load_default_config()
        cfg.dlc.id = DLC_ID
        cfg.dlc.json_name = 'songs_xx'
        old_output = ConvertFiles._output_dir
        self.addCleanup(lambda: setattr(ConvertFiles, '_output_dir', old_output))
        ConvertFiles._output_dir = self.tmp.name
        ConvertFiles.handle_xml_or_json(DLC_ID, CORE_ID, 'songs_xx.json', Path(self.tmp.name),
                                        {'TITLE': 'T', 'ARTIST': 'A', 'YEAR': '2002-05-01'},
                                        'TAx', ConvertFiles.JSON_FORMAT, 'TAx_meta.xml', cfg)
        json_path = os.path.join(self.tmp.name, DLC_ID, 'romfs', 'songs_xx.json')
        with open(json_path, encoding='utf-8') as f:
            data = json.load(f)
        self.assertEqual(data['songs'][0]['year'], 2002)

    def test_pitch_values_without_notes(self):
        txt = {'notes': [['F', '0', '4', '1', 'la', 0]]}
        self.assertEqual(PitchAnalyzer.get_txt_pitch_values(txt),
                         {'average': 0, 'min': 0, 'max': 0, 'median': 0, 'count': 0, 'all': []})
        self.assertEqual(PitchAnalyzer.get_pitch_correction_suggestion_fast(txt, 43, 81), 0)

    def test_pitch_correction_shifts_whole_octaves_into_the_game_range(self):
        def txt(*pitches):
            return {'notes': [[':', '0', '4', str(p), 'la'] for p in pitches]}
        # typical UltraStar files (octave 0) keep the usual +48
        self.assertEqual(PitchAnalyzer.get_pitch_correction_suggestion_fast(txt(1, 5, 10, 12), 43, 81), 48)
        # notes already in range are left alone
        self.assertEqual(PitchAnalyzer.get_pitch_correction_suggestion_fast(txt(60, 62, 64), 43, 81), 0)
        # high notes move down octaves instead of being pushed out of range with +48
        self.assertEqual(PitchAnalyzer.get_pitch_correction_suggestion_fast(txt(80, 85, 95), 43, 81), -24)
        # an explicit offset written by the extractors wins
        explicit = txt(1, 5)
        explicit['LETSSINGPITCHOFFSET'] = '36'
        self.assertEqual(PitchAnalyzer.get_pitch_correction_suggestion_fast(explicit, 43, 81), 36)

    def test_txt_parser_is_case_insensitive_and_tolerates_a_missing_lyric(self):
        import UltrastarToSingit
        path = os.path.join(self.tmp.name, 'song.txt')
        with open(path, 'w') as f:
            f.write('\n'.join(['#title:Lower', '#artist:A', '#bpm:120', '#gap:0',
                               '#medleystartbeat:0', '#medleyendbeat:4',
                               ': 0 4 60 hello', ': 4 4 62', 'E']) + '\n')
        data = UltrastarToSingit.parse_file(path)
        self.assertEqual(data['BPM'], '120')
        self.assertEqual(data['TITLE'], 'Lower')
        sing_it = UltrastarToSingit.map_data(data, 30.0, 0, input_file_name=path)
        self.assertEqual(len(sing_it['notes']), 2)

    def test_lyrics_keep_accents_in_the_modern_charts_only(self):
        import UltrastarToSingit
        path = os.path.join(self.tmp.name, 'song.txt')
        with open(path, 'w') as f:
            f.write('\n'.join(['#TITLE:Canción', '#ARTIST:A', '#BPM:120', '#GAP:0',
                               '#MEDLEYSTARTBEAT:0', '#MEDLEYENDBEAT:4',
                               ': 0 4 60 corazón', ': 4 4 62 niño', 'E']) + '\n')
        modern = UltrastarToSingit.main(path, song_duration=30.0, pitch_corr=0, s='m',
                                        directory=self.tmp.name, output_type=UltrastarToSingit.JSON,
                                        ignore_medley=False)
        legacy = UltrastarToSingit.main(path, song_duration=30.0, pitch_corr=0, s='l',
                                        directory=self.tmp.name, output_type=UltrastarToSingit.XML,
                                        ignore_medley=False)
        self.assertTrue(any('corazón' in n['value'] for n in modern['notes']))
        self.assertTrue(all('corazón' not in n['value'] for n in legacy['notes']))

    def test_source_files_skip_the_converted_cache(self):
        song_dir = Path(self.tmp.name) / 'song'
        song_dir.mkdir()
        for name in ('Clip.mp4', 'Asong.mp4', 'Asong_cover.mp4'):
            write_bytes(os.path.join(song_dir, name), b'x')
        mp4s = [p for p in song_dir.iterdir() if p.suffix == '.mp4']
        self.assertEqual([p.name for p in ConvertFiles._source_files(mp4s, 'Asong')], ['Clip.mp4'])
        caches = [p for p in mp4s if p.name.startswith('Asong')]
        self.assertEqual([p.name for p in ConvertFiles._source_files(caches, 'Asong')],
                         ['Asong.mp4', 'Asong_cover.mp4'])

    def test_held_note_space_ends_the_word_in_the_lyrics(self):
        import UltrastarToSingit
        path = os.path.join(self.tmp.name, 'song.txt')
        with open(path, 'w') as f:
            f.write('\n'.join(['#TITLE:T', '#ARTIST:A', '#BPM:120', '#GAP:0',
                               '#MEDLEYSTARTBEAT:0', '#MEDLEYENDBEAT:4',
                               ': 0 4 60 side', ': 4 4 60 ~ ', ': 8 4 60 by', 'E']) + '\n')
        sing_it = UltrastarToSingit.main(path, song_duration=30.0, pitch_corr=0, s='t',
                                         directory=self.tmp.name, output_type=UltrastarToSingit.JSON,
                                         ignore_medley=False)
        self.assertEqual([t['value'] for t in sing_it['text']], ['side ', 'by'])

    def test_cli_flags_enable_tweaks(self):
        captured = {}
        with mock.patch.object(ConvertFiles, 'main', lambda cfg: captured.setdefault('cfg', cfg)):
            with mock.patch.object(sys, 'argv', ['prog', '--cli', '--still-video']):
                LetsSingUltraStarConverter._run_cli()
        self.assertTrue(captured['cfg'].conversion_tweaks.enable)
        self.assertTrue(captured['cfg'].conversion_tweaks.still_video)

    def test_cli_incremental_flag(self):
        captured = {}
        with mock.patch.object(ConvertFiles, 'main', lambda cfg: captured.setdefault('cfg', cfg)):
            with mock.patch.object(sys, 'argv', ['prog', '--cli', '--incremental']):
                LetsSingUltraStarConverter._run_cli()
        self.assertTrue(captured['cfg'].conversion_tweaks.enable)
        self.assertTrue(captured['cfg'].conversion_tweaks.incremental)

    def test_append_line_adds_missing_newline(self):
        path = os.path.join(self.tmp.name, 'name.txt')
        with open(path, 'w') as f:
            f.write('OldSong')
        ConvertFiles._append_line(path, 'TAsong')
        with open(path) as f:
            self.assertEqual(f.read().splitlines(), ['OldSong', 'TAsong'])

    def test_bink_encodes_from_mjpeg_avi_in_a_temp_folder(self):
        bink_calls = []

        def fake_run(args, **kw):
            if args[0] == 'radvideo64.exe':
                bink_calls.append(args)
                write_bytes(args[3], b'x' * ConvertFiles.MIN_VALID_BK2_BYTES)
            else:  # the ffmpeg pass that builds the MJPEG AVI
                self.assertIn('mjpeg', args)
                write_bytes(args[-1], b'avi')
            return mock.Mock()

        src_dir = os.path.join(self.tmp.name, 'My Songs with spaces')
        os.makedirs(src_dir)
        src = os.path.join(src_dir, 'Song - Test.mp4')
        write_bytes(src, b'video')
        with mock.patch.object(ConvertFiles, '_rad_path', 'radvideo64.exe'), \
             mock.patch.object(ConvertFiles, '_bink_switch_set', None), \
             mock.patch.object(ConvertFiles.subprocess, 'run', fake_run):
            ok = ConvertFiles.create_video_bink(src, Path(self.tmp.name), 'X.bk2', None)
            ok2 = ConvertFiles.create_video_bink(src, Path(self.tmp.name), 'Y.bk2', 37)
        self.assertTrue(ok)
        self.assertTrue(ok2)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, 'X.bk2')))
        args = bink_calls[0]
        self.assertEqual(os.path.basename(args[2]), 'input.avi')
        self.assertEqual(os.path.basename(args[3]), 'output.bk2')
        self.assertEqual(args[4:], ['/V200', '/L-1', '/D100', '/#'])
        self.assertIn('/D37', bink_calls[1])
        self.assertNotIn('My Songs with spaces', args[2])

    def test_bink_tries_other_switch_sets_when_rad_rejects_the_line(self):
        attempts = []

        def fake_run(args, **kw):
            if args[0] == 'radvideo64.exe':
                attempts.append(list(args[4:]))
                if len(attempts) == 1:
                    return mock.Mock(returncode=8005, stdout='', stderr='')
                write_bytes(args[3], b'x' * ConvertFiles.MIN_VALID_BK2_BYTES)
                return mock.Mock(returncode=0, stdout='', stderr='')
            write_bytes(args[-1], b'avi')
            return mock.Mock(returncode=0, stdout='', stderr='')

        src = os.path.join(self.tmp.name, 'in.mp4')
        write_bytes(src, b'video')
        with mock.patch.object(ConvertFiles, '_rad_path', 'radvideo64.exe'), \
             mock.patch.object(ConvertFiles, '_bink_switch_set', None), \
             mock.patch.object(ConvertFiles.subprocess, 'run', fake_run):
            ok = ConvertFiles.create_video_bink(src, Path(self.tmp.name), 'X.bk2', 100,
                                                duration=100.0, max_size_mb=50)
        self.assertTrue(ok)
        self.assertEqual(len(attempts), 2)
        self.assertNotEqual(attempts[0], attempts[1])
        self.assertIn('/D524288', attempts[1])

    def test_bink_data_rate_comes_from_the_video_size_limit(self):
        bink_calls = []

        def fake_run(args, **kw):
            if args[0] == 'radvideo64.exe':
                bink_calls.append(args)
                write_bytes(args[3], b'x' * ConvertFiles.MIN_VALID_BK2_BYTES)
            else:
                write_bytes(args[-1], b'avi')
            return mock.Mock(stdout='', stderr='')

        src = os.path.join(self.tmp.name, 'in.mp4')
        write_bytes(src, b'video')
        with mock.patch.object(ConvertFiles, '_rad_path', 'radvideo64.exe'), \
             mock.patch.object(ConvertFiles, '_bink_switch_set', None), \
             mock.patch.object(ConvertFiles.subprocess, 'run', fake_run):
            ConvertFiles.create_video_bink(src, Path(self.tmp.name), 'X.bk2', 100,
                                           duration=100.0, max_size_mb=50)
        self.assertIn('/D524288', bink_calls[0])  # 50 MB over 100 s, bytes per second

    def test_bink_tries_another_input_format_when_the_clip_is_rejected(self):
        calls = []

        def fake_run(args, **kw):
            if args[0] == 'radvideo64.exe':
                calls.append(args)
                if len(calls) == 1:
                    return mock.Mock(returncode=8002, stdout='', stderr='')
                write_bytes(args[3], b'x' * ConvertFiles.MIN_VALID_BK2_BYTES)
                return mock.Mock(returncode=0, stdout='', stderr='')
            write_bytes(args[-1], b'avi')
            return mock.Mock(returncode=0, stdout='', stderr='')

        src = os.path.join(self.tmp.name, 'in.mp4')
        write_bytes(src, b'video')
        with mock.patch.object(ConvertFiles, '_rad_path', 'radvideo64.exe'), \
             mock.patch.object(ConvertFiles, '_bink_switch_set', None), \
             mock.patch.object(ConvertFiles.subprocess, 'run', fake_run):
            ok = ConvertFiles.create_video_bink(src, Path(self.tmp.name), 'X.bk2', 100)
        self.assertTrue(ok)
        self.assertEqual(os.path.basename(calls[0][2]), 'input.avi')
        self.assertEqual(os.path.basename(calls[1][2]), 'input.mp4')

    def test_bink_failure_does_not_create_the_bk2(self):
        src = os.path.join(self.tmp.name, 'in.mp4')
        write_bytes(src, b'video')

        def fake_run(args, **kw):
            if args[0] != 'radvideo64.exe':
                write_bytes(args[-1], b'avi')
            return mock.Mock(stdout='', stderr='binkc error text')

        with mock.patch.object(ConvertFiles, '_rad_path', 'radvideo64.exe'), \
             mock.patch.object(ConvertFiles, '_bink_switch_set', None), \
             mock.patch.object(ConvertFiles.subprocess, 'run', fake_run):
            ok = ConvertFiles.create_video_bink(src, Path(self.tmp.name), 'X.bk2', 100)
        self.assertFalse(ok)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, 'X.bk2')))

    def test_json_genre_maps_rap_to_hiphop(self):
        self.assertEqual(ConvertFiles.match_genre({'GENRE': 'Hip-Hop'}), 'Rap')
        self.assertEqual(ConvertFiles._modern_genre('Rap'), 'HipHop')
        self.assertEqual(ConvertFiles._modern_genre('Rock'), 'Rock')

    def test_default_config_targets_lets_sing_2025(self):
        cfg = ConvertFiles.resolve_config(load_default_config())
        self.assertEqual(cfg.core.id, '01001C101ED10000')
        self.assertEqual(cfg.dlc.json_name, 'songs_int')
        self.assertEqual(ConvertFiles.get_output_format(cfg), ConvertFiles.JSON_FORMAT)

    def test_multi_txt_is_picked_last(self):
        song_dir = Path(self.tmp.name) / 'song'
        song_dir.mkdir()
        (song_dir / 'Artist - Song.txt').write_text('x')
        (song_dir / 'Artist - Song [DUET].txt').write_text('x')
        (song_dir / 'Artist - Song [MULTI].txt').write_text('x')
        self.assertEqual(ConvertFiles._sorted_txt_files(song_dir)[-1].name, 'Artist - Song [MULTI].txt')

    def test_json_row_is_replaced_not_duplicated(self):
        cfg = load_default_config()
        cfg.dlc.id = DLC_ID
        cfg.dlc.json_name = 'songs_xx'
        old_output = ConvertFiles._output_dir
        self.addCleanup(lambda: setattr(ConvertFiles, '_output_dir', old_output))
        ConvertFiles._output_dir = self.tmp.name
        song = {'id': 'TAx', 'title': 'T'}
        ConvertFiles.add_song_to_json(DLC_ID, 'songs_xx.json', song, cfg)
        ConvertFiles.add_song_to_json(DLC_ID, 'songs_xx.json', dict(song), cfg)
        with open(os.path.join(self.tmp.name, DLC_ID, 'romfs', 'songs_xx.json'), encoding='utf-8') as f:
            self.assertEqual([s['id'] for s in json.load(f)['songs']], ['TAx'])

    def test_existing_dlc_song_ids_reads_json(self):
        json_path = os.path.join(self.tmp.name, 'songs_int.json')
        with open(json_path, 'w', encoding='utf-8') as f:
            json.dump({'name': 'int', 'songs': [{'id': 'RetailSong'}]}, f)
        cfg = load_default_config()
        cfg.conversion_tweaks.enable = True
        cfg.conversion_tweaks.dlc_songs.include = True
        cfg.conversion_tweaks.dlc_songs.songs_json_path = json_path
        self.assertEqual(ConvertFiles._existing_dlc_song_ids(cfg), {'RetailSong'})

    def test_delete_output_folder_failure_aborts_conversion(self):
        cfg = load_default_config()
        cfg.folders.input = self.tmp.name
        cfg.folders.output = os.path.join(self.tmp.name, 'out')
        cfg.dlc.id = DLC_ID
        cfg.core.id = CORE_ID
        os.makedirs(cfg.folders.output)
        with mock.patch.object(ConvertFiles.shutil, 'rmtree', side_effect=PermissionError('locked')):
            with self.assertRaises(RuntimeError):
                ConvertFiles.main(cfg)


if __name__ == '__main__':
    unittest.main()
