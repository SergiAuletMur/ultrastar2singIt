"""Conversion flow tests: songs with missing files are skipped and the indexes
(name.txt / SongsDLC.tsv) never list a song whose files were not written."""
import json
import os
import sys
import tempfile
import unittest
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

    def run_conversion(self):
        cfg = load_default_config()
        cfg.folders.input = self.input_dir
        cfg.folders.output = self.output_dir
        cfg.dlc.id = DLC_ID
        cfg.core.id = CORE_ID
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
                         {'average': 0, 'min': 0, 'max': 0, 'median': 0})
        self.assertEqual(PitchAnalyzer.get_pitch_correction_suggestion_fast(txt, 43, 81), 48)

    def test_cli_flags_enable_tweaks(self):
        captured = {}
        with mock.patch.object(ConvertFiles, 'main', lambda cfg: captured.setdefault('cfg', cfg)):
            with mock.patch.object(sys, 'argv', ['prog', '--cli', '--still-video']):
                LetsSingUltraStarConverter._run_cli()
        self.assertTrue(captured['cfg'].conversion_tweaks.enable)
        self.assertTrue(captured['cfg'].conversion_tweaks.still_video)

    def test_append_line_adds_missing_newline(self):
        path = os.path.join(self.tmp.name, 'name.txt')
        with open(path, 'w') as f:
            f.write('OldSong')
        ConvertFiles._append_line(path, 'TAsong')
        with open(path) as f:
            self.assertEqual(f.read().splitlines(), ['OldSong', 'TAsong'])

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
