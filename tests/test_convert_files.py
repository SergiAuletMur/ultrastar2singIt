"""Conversion flow tests: songs with missing files are skipped and the indexes
(name.txt / SongsDLC.tsv) never list a song whose files were not written."""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import ConvertFiles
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


if __name__ == '__main__':
    unittest.main()
