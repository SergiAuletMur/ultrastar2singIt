"""Regression tests for the duet and solo vxla charts.

Let's Sing 2022/2023 closes on start when a chart breaks the layout of the retail
charts (see Debug full audit/BlueMonday_duet.vxla), so these tests pin the format
invariants and the exact split the converter ships.
"""
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import UltrastarToSingit as U

RETAIL_DUET = os.path.join(ROOT, 'Debug full audit', 'BlueMonday_duet.vxla')

DUET_LAYERS = ['challenge', 'pages', 'lyrics', 'lyrics_cut', 'notes',
               'pages2', 'lyrics2', 'lyrics2_cut', 'notes2']
SOLO_LAYERS = ['structure', 'challenge', 'pages', 'lyrics', 'lyrics_cut',
               'notes', 'notes_golden']
MODERN_SOLO_LAYERS = ['segments', 'pages', 'lyrics', 'notes_full', 'language']
MODERN_FEAT_LAYERS = ['segments', 'pages', 'lyrics', 'notes_full',
                      'pages2', 'lyrics2', 'notes2_full', 'language']


def song(lines, chorus=(), gap=0.2, line_len=2.0, pause_after=None, pause=3.0):
    """Builds a sing_it with one page and two notes per line."""
    notes, pages = [], []
    t = 0.0
    for index, lyric in enumerate(lines):
        line_gap = pause if pause_after is not None and index == pause_after else gap
        pages.append({"t1": t, "t2": t + line_len + line_gap, "value": ""})
        notes.append({"t1": t, "t2": t + 1.0, "value": f"#p60#.{lyric}-", "player": 0})
        notes.append({"t1": t + 1.0, "t2": t + line_len, "value": f"#p60#.{lyric}", "player": 0})
        t += line_len + line_gap
    structure = [{"t1": pages[i]["t1"], "t2": pages[i]["t2"], "value": "feat"} for i in chorus]
    text = [{"t1": n["t1"], "t2": n["t2"], "value": U._note_lyric(n["value"])} for n in notes]
    return {"text": text, "notes": notes, "pages": pages, "structure": structure, "is_duet": False}


def page_singers(sing_it, player_one, player_two):
    """One char per page: '1', '2', 'B' (both) or '?' (mixed)."""
    ids1 = {id(n) for n in player_one}
    ids2 = {id(n) for n in player_two}
    out = []
    for page in sing_it["pages"]:
        notes = [n for n in sing_it["notes"] if page["t1"] <= n["t1"] < page["t2"]]
        in1 = all(id(n) in ids1 for n in notes)
        in2 = all(id(n) in ids2 for n in notes)
        out.append("B" if in1 and in2 else ("1" if in1 else ("2" if in2 else "?")))
    return "".join(out)


def r3(value):
    """The chart stores times with three decimals."""
    return round(value, 3)


def layers_of(path):
    root = ET.parse(path).getroot()
    layers = {layer.get('name'): layer for layer in root.findall('IntervalLayer')}
    intervals = {name: [(float(i.get('t1')), float(i.get('t2')), i.get('value'))
                        for i in layer.findall('Interval')]
                 for name, layer in layers.items()}
    return root, layers, intervals


class AutoSplitDuetTest(unittest.TestCase):

    def test_empty_song(self):
        self.assertEqual(U._auto_split_duet({"pages": [], "notes": [], "structure": []}), ([], []))

    def test_alternates_blocks_of_lines(self):
        sing_it = song([f"line{i}" for i in range(6)])
        p1, p2 = U._auto_split_duet(sing_it)
        self.assertEqual(page_singers(sing_it, p1, p2), "111122")

    def test_block_is_cut_at_a_pause(self):
        sing_it = song([f"line{i}" for i in range(6)], pause_after=1)
        p1, p2 = U._auto_split_duet(sing_it)
        self.assertEqual(page_singers(sing_it, p1, p2), "112222")

    def test_block_is_capped_at_four_lines(self):
        sing_it = song([f"line{i}" for i in range(10)])
        p1, p2 = U._auto_split_duet(sing_it)
        self.assertEqual(page_singers(sing_it, p1, p2), "1111222211")

    def test_uniform_slow_pauses_keep_four_line_blocks(self):
        sing_it = song([f"line{i}" for i in range(12)], gap=1.2)
        p1, p2 = U._auto_split_duet(sing_it)
        self.assertEqual(page_singers(sing_it, p1, p2), "111122221111")

    def test_chorus_goes_to_both(self):
        sing_it = song([f"line{i}" for i in range(4)], chorus=(1, 2))
        p1, p2 = U._auto_split_duet(sing_it)
        self.assertEqual(page_singers(sing_it, p1, p2), "1BB2")

    def test_every_note_lands_once_or_in_both(self):
        sing_it = song([f"line{i}" for i in range(8)], chorus=(3, 4))
        p1, p2 = U._auto_split_duet(sing_it)
        ids1, ids2 = {id(n) for n in p1}, {id(n) for n in p2}
        for note in sing_it["notes"]:
            in1, in2 = id(note) in ids1, id(note) in ids2
            self.assertTrue(in1 or in2)
            if not in1 or not in2:
                self.assertNotEqual(in1, in2)

    def test_notes_stay_chronological(self):
        sing_it = song([f"line{i}" for i in range(8)], chorus=(3, 4))
        p1, p2 = U._auto_split_duet(sing_it)
        for player in (p1, p2):
            self.assertEqual([n["t1"] for n in player], sorted(n["t1"] for n in player))



class DuetChartTest(unittest.TestCase):

    def write_chart(self, sing_it):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.assertTrue(U.write_duet_vxla_file(sing_it, 'x_duet.vxla', tmp.name, auto_duet_for_solo=True))
        return layers_of(os.path.join(tmp.name, 'x_duet.vxla'))

    def test_retail_layers_in_order(self):
        root, layers, _ = self.write_chart(song(["a", "b", "c", "d"], chorus=(1,)))
        self.assertEqual(root.get('version'), '2.0')
        self.assertEqual(list(layers), DUET_LAYERS)
        for layer in layers.values():
            self.assertEqual(layer.get('units'), '')
            self.assertEqual(layer.get('description'), '')

    def test_lyrics_and_notes_counts_match(self):
        _, _, iv = self.write_chart(song(["a", "b", "c", "d"], chorus=(1,)))
        self.assertEqual(len(iv['lyrics']), len(iv['lyrics_cut']))
        self.assertEqual(len(iv['lyrics']), len(iv['notes']))
        self.assertEqual(len(iv['lyrics2']), len(iv['lyrics2_cut']))
        self.assertEqual(len(iv['lyrics2']), len(iv['notes2']))
        self.assertTrue(len(iv['notes']) and len(iv['notes2']))

    def test_pages_shared_by_both_players(self):
        sing_it = song(["a", "b", "c", "d"])
        _, _, iv = self.write_chart(sing_it)
        expected = [(r3(p["t1"]), r3(p["t2"])) for p in sing_it["pages"]]
        self.assertEqual([(a, b) for a, b, _ in iv['pages']], expected)
        self.assertEqual([(a, b) for a, b, _ in iv['pages2']], expected)

    def test_challenge_spans_all_notes(self):
        sing_it = song(["a", "b", "c", "d"])
        _, _, iv = self.write_chart(sing_it)
        self.assertEqual(len(iv['challenge']), 1)
        t1, t2, value = iv['challenge'][0]
        self.assertEqual(value, '')
        self.assertEqual(t1, r3(min(n["t1"] for n in sing_it["notes"])))
        self.assertEqual(t2, r3(max(n["t2"] for n in sing_it["notes"])))

    def test_intervals_are_sorted_and_valid(self):
        sing_it = song([f"line{i}" for i in range(6)], chorus=(2, 3))
        _, _, iv = self.write_chart(sing_it)
        for name in ('lyrics', 'lyrics_cut', 'notes', 'lyrics2', 'lyrics2_cut', 'notes2'):
            intervals = iv[name]
            self.assertEqual([a for a, _, _ in intervals], sorted(a for a, _, _ in intervals), name)
            for (a, b, _), (c, _, _) in zip(intervals, intervals[1:]):
                self.assertLessEqual(b, c + 1e-9, name)
            for a, b, _ in intervals:
                self.assertLess(a, b, name)

    def test_pitches_numeric_and_lyrics_clean(self):
        sing_it = song(["a", "b"], chorus=(0,))
        sing_it["notes"][1]["value"] += "#g5"
        _, _, iv = self.write_chart(sing_it)
        for name in ('notes', 'notes2'):
            for _, _, value in iv[name]:
                self.assertTrue(value.isdigit(), value)
        for name in ('lyrics', 'lyrics_cut', 'lyrics2', 'lyrics2_cut'):
            for _, _, value in iv[name]:
                self.assertNotIn('#g5', value)

    def test_union_of_players_is_the_song(self):
        sing_it = song([f"line{i}" for i in range(6)], chorus=(2, 3))
        _, _, iv = self.write_chart(sing_it)
        p1 = {(a, b) for a, b, _ in iv['notes']}
        p2 = {(a, b) for a, b, _ in iv['notes2']}
        self.assertEqual(p1 | p2, {(r3(n["t1"]), r3(n["t2"])) for n in sing_it["notes"]})
        chorus = sing_it["structure"]
        for t1, t2 in p1 & p2:
            middle = (t1 + t2) / 2
            self.assertTrue(any(s["t1"] <= middle <= s["t2"] for s in chorus))

    def test_no_notes_returns_false(self):
        empty = {"text": [], "notes": [], "pages": [], "structure": [], "is_duet": False}
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(U.write_duet_vxla_file(empty, 'x_duet.vxla', tmp, auto_duet_for_solo=True))

    def test_duet_with_only_player_two_is_split_automatically(self):
        sing_it = song(["a", "b", "c"])
        sing_it["is_duet"] = True
        for note in sing_it["notes"]:
            note["player"] = 2
        _, _, iv = self.write_chart(sing_it)
        self.assertTrue(len(iv['notes']))
        self.assertTrue(len(iv['notes2']))

    def test_p1_p2_markers_are_used_as_is(self):
        sing_it = song(["a", "b", "c"])
        sing_it["is_duet"] = True
        sing_it["notes"][0]["player"] = 1
        sing_it["notes"][1]["player"] = 1
        sing_it["notes"][2]["player"] = 2
        sing_it["notes"][3]["player"] = 2
        sing_it["notes"][4]["player"] = 1
        sing_it["notes"][5]["player"] = 1
        _, _, iv = self.write_chart(sing_it)
        self.assertEqual(len(iv['notes']), 4)
        self.assertEqual(len(iv['notes2']), 2)



class SoloChartTest(unittest.TestCase):

    def test_legacy_layout_and_alignment(self):
        sing_it = song(["a", "b", "c"])
        sing_it["notes"][0]["value"] += "#g5"
        with tempfile.TemporaryDirectory() as tmp:
            U.write_vxla_file(sing_it, 'x.vxla', tmp, 10.0, U.XML)
            root, layers, iv = layers_of(os.path.join(tmp, 'x.vxla'))
        self.assertEqual(root.get('version'), '2.0')
        self.assertEqual(list(layers), SOLO_LAYERS)
        self.assertEqual(len(iv['lyrics_cut']), len(iv['notes']))
        self.assertEqual(len(iv['lyrics']), len(iv['notes']))
        self.assertEqual(len(iv['notes_golden']), 1)
        self.assertEqual(iv['notes_golden'][0][2], '5')
        self.assertIn((iv['notes_golden'][0][0], iv['notes_golden'][0][1]),
                      {(a, b) for a, b, _ in iv['notes']})
        self.assertEqual(iv['challenge'][0][0], r3(min(n["t1"] for n in sing_it["notes"])))
        self.assertEqual(iv['challenge'][0][1], r3(max(n["t2"] for n in sing_it["notes"])))


class ModernChartTest(unittest.TestCase):
    """2024+ charts (Let's Sing 2025): 3.0 layout with the feat chart in vxla_feat."""

    def write_solo(self, sing_it):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        U.write_vxla_file(sing_it, 'x.vxla', tmp.name, 10.0, U.JSON)
        return layers_of(os.path.join(tmp.name, 'x.vxla'))

    def write_feat(self, sing_it):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.assertTrue(U.write_feat_vxla_file(sing_it, 'x_feat.vxla', tmp.name, auto_duet_for_solo=True))
        return layers_of(os.path.join(tmp.name, 'x_feat.vxla'))

    def test_solo_layout_of_the_2024_charts(self):
        sing_it = song(["a", "b", "c"])
        sing_it["notes"][0]["value"] += "#g5"
        root, layers, iv = self.write_solo(sing_it)
        self.assertEqual(root.get('version'), '3.0')
        self.assertEqual(list(layers), MODERN_SOLO_LAYERS)
        self.assertEqual([v for _, _, v in iv['notes_full']], [n["value"] for n in sing_it["notes"]])
        self.assertEqual([v for _, _, v in iv['lyrics']], [t["value"] for t in sing_it["text"]])
        for _, _, value in iv['lyrics']:
            self.assertNotIn('#p', value)
            self.assertNotIn('#g5', value)
        self.assertIn('#g5', iv['notes_full'][0][2])
        self.assertEqual(iv['language'], [(0.0, 10.0, 'english')])

    def test_language_layer_uses_the_txt_language(self):
        sing_it = song(["a", "b"])
        sing_it["language"] = "spanish"
        _, _, iv = self.write_solo(sing_it)
        self.assertEqual(iv['language'], [(0.0, 10.0, 'spanish')])
        self.assertEqual(U._vxla_language({'LANGUAGE': 'Spanish'}), 'spanish')
        self.assertEqual(U._vxla_language({'LANGUAGE': 'Français'}), 'french')
        self.assertEqual(U._vxla_language({}), 'english')

    def test_modern_notes_strip_the_txt_word_spacing(self):
        self.assertEqual(U._modern_note_value('#p60#. word#g5'), '#p60#.word#g5')
        self.assertEqual(U._modern_note_value('#p60#. word'), '#p60#.word')
        self.assertEqual(U._modern_note_value('#p60#.-'), '#p60#.-')

    def test_segments_cover_the_whole_song_at_page_starts(self):
        sing_it = song(["a", "b", "c", "d"], chorus=(1,))
        _, _, solo = self.write_solo(sing_it)
        _, _, feat = self.write_feat(sing_it)
        self.assertEqual(solo['segments'], feat['segments'])
        segments = solo['segments']
        self.assertEqual(segments[0][0], 0.0)
        self.assertEqual(segments[-1][1], r3(sing_it["pages"][-1]["t2"]))
        for (_, b1, _), (a2, _, _) in zip(segments, segments[1:]):
            self.assertEqual(b1, a2)
        page_starts = {r3(p["t1"]) for p in sing_it["pages"]}
        for a, _, _ in segments:
            self.assertIn(a, page_starts)
        chorus_page = sing_it["pages"][1]
        middle = (chorus_page["t1"] + chorus_page["t2"]) / 2
        self.assertEqual(next(v for a, b, v in segments if a <= middle <= b), 'feat')

    def test_modern_file_is_utf8_with_declaration(self):
        with tempfile.TemporaryDirectory() as tmp:
            sing_it = song(["a", "b"])
            sing_it["notes"][0]["value"] = "#p60#.canción-"
            U.write_vxla_file(sing_it, 'x.vxla', tmp, 10.0, U.JSON)
            with open(os.path.join(tmp, 'x.vxla'), 'rb') as f:
                raw = f.read()
        self.assertTrue(raw.startswith(b'<?xml version="1.0" encoding="UTF-8"?>'))
        self.assertIn('canción'.encode('utf-8'), raw)
        # the 3.0 charts are converted on Windows: same CRLF line endings
        self.assertIn(b'\r\n', raw)

    def test_feat_layout_of_the_2024_charts(self):
        sing_it = song([f"line{i}" for i in range(6)], chorus=(2, 3))
        root, layers, iv = self.write_feat(sing_it)
        self.assertEqual(root.get('version'), '3.0')
        self.assertEqual(list(layers), MODERN_FEAT_LAYERS)
        for name in ('notes_full', 'notes2_full'):
            for _, _, value in iv[name]:
                self.assertTrue(value.startswith('#p'), value)
        for name in ('lyrics', 'lyrics2'):
            for _, _, value in iv[name]:
                self.assertNotIn('#p', value)
        self.assertTrue(len(iv['notes_full']) and len(iv['notes2_full']))

    def test_feat_voice_one_is_the_first_singer_and_voice_two_takes_the_rest(self):
        sing_it = song([f"line{i}" for i in range(6)], chorus=(2, 3))
        p1, p2 = U._duet_players(sing_it)
        one_ids = {id(n) for n in p1}
        voice_two = [n for n in p2 if id(n) not in one_ids]
        _, _, iv = self.write_feat(sing_it)
        self.assertEqual([v for _, _, v in iv['notes_full']], [n["value"] for n in p1])
        self.assertEqual([v for _, _, v in iv['lyrics']],
                         [U._note_lyric(n["value"]) for n in p1])
        self.assertEqual([v for _, _, v in iv['notes2_full']], [n["value"] for n in voice_two])
        self.assertEqual([v for _, _, v in iv['lyrics2']],
                         [U._note_lyric(n["value"]) for n in voice_two])
        v1 = {(r3(n["t1"]), r3(n["t2"])) for n in p1}
        v2 = {(r3(n["t1"]), r3(n["t2"])) for n in voice_two}
        self.assertTrue(v2)
        self.assertFalse(v1 & v2)
        chorus = {(r3(n["t1"]), r3(n["t2"])) for n in sing_it["notes"]
                  if any(s["t1"] <= (n["t1"] + n["t2"]) / 2 <= s["t2"] for s in sing_it["structure"])}
        self.assertTrue(chorus)
        self.assertTrue(chorus <= v1)
        self.assertFalse(chorus & v2)

    def test_feat_pages_shared_by_both_players(self):
        sing_it = song(["a", "b", "c", "d"])
        _, _, iv = self.write_feat(sing_it)
        expected = [(r3(p["t1"]), r3(p["t2"])) for p in sing_it["pages"]]
        self.assertEqual([(a, b) for a, b, _ in iv['pages']], expected)
        self.assertEqual([(a, b) for a, b, _ in iv['pages2']], expected)

    def test_feat_p1_p2_markers_are_used_as_is(self):
        sing_it = song(["a", "b", "c"])
        sing_it["is_duet"] = True
        sing_it["notes"][0]["player"] = 1
        sing_it["notes"][1]["player"] = 1
        sing_it["notes"][2]["player"] = 2
        sing_it["notes"][3]["player"] = 2
        sing_it["notes"][4]["player"] = 1
        sing_it["notes"][5]["player"] = 1
        _, _, iv = self.write_feat(sing_it)
        self.assertEqual(len(iv['notes_full']), 4)
        self.assertEqual(len(iv['notes2_full']), 2)

    def test_feat_keeps_golden_notes(self):
        sing_it = song(["a", "b", "c", "d"], chorus=(1,))
        for note in sing_it["notes"]:
            note["value"] += "#g5"
        _, _, iv = self.write_feat(sing_it)
        values = [v for _, _, v in iv['notes_full']] + [v for _, _, v in iv['notes2_full']]
        self.assertTrue(values)
        self.assertTrue(all('#g5' in v for v in values))

    def test_feat_with_only_player_two_is_split_automatically(self):
        sing_it = song(["a", "b", "c"])
        sing_it["is_duet"] = True
        for note in sing_it["notes"]:
            note["player"] = 2
        _, _, iv = self.write_feat(sing_it)
        self.assertTrue(len(iv['notes_full']))
        self.assertTrue(len(iv['notes2_full']))

    def test_p3_lines_are_sung_by_both(self):
        with tempfile.TemporaryDirectory() as tmp:
            txt = os.path.join(tmp, 'test.txt')
            with open(txt, 'w') as f:
                f.write('\n'.join(['#TITLE:T', '#ARTIST:A', '#BPM:120', '#GAP:0',
                                   '#MEDLEYSTARTBEAT:0', '#MEDLEYENDBEAT:4',
                                   'P1', ': 0 2 1 hello', 'P2', ': 2 2 1 world', 'P3', ': 4 2 1 both', 'E']) + '\n')
            sing_it = U.main(txt, 60.0, 0, s='t', directory=tmp, output_type=U.JSON, ignore_medley=False)
            self.assertTrue(sing_it["is_duet"])
            self.assertTrue(U.write_feat_vxla_file(sing_it, 't_feat.vxla', tmp, auto_duet_for_solo=True))
            _, _, iv = layers_of(os.path.join(tmp, 't_feat.vxla'))
        p1 = [v for _, _, v in iv['notes_full']]
        p2 = [v for _, _, v in iv['notes2_full']]
        self.assertEqual(len(p1), 2)
        self.assertEqual(len(p2), 1)
        self.assertIn('hello', p1[0])
        self.assertIn('both', p1[-1])
        self.assertIn('world', p2[0])
        # P3 is sung by both: it sits in a 'feat' segment, where both players sing voice 1
        both = [t for t in iv['notes_full'] if 'both' in t[2]][0]
        self.assertTrue(any(a <= both[0] < b for a, b, v in iv['segments'] if v == 'feat'))

    def test_feat_no_notes_returns_false(self):
        empty = {"text": [], "notes": [], "pages": [], "structure": [], "is_duet": False}
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(U.write_feat_vxla_file(empty, 'x_feat.vxla', tmp, auto_duet_for_solo=True))

    def test_feat_needs_a_duet_without_auto_split(self):
        sing_it = song(["a", "b"])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(U.write_feat_vxla_file(sing_it, 'x_feat.vxla', tmp, auto_duet_for_solo=False))


WORDS = ['alpha', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot', 'golf', 'hotel',
         'india', 'juliet', 'kilo', 'lima', 'mike', 'november', 'oscar', 'papa']


def write_ultrastar_txt(path, line_count, chorus_lines):
    lines = [f'{WORDS[i % 16]} {WORDS[(i + 5) % 16]}' for i in range(line_count)]
    out = ['#TITLE:Test Song', '#ARTIST:Test Artist', '#BPM:120', '#GAP:0']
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
    out.append(f'#MEDLEYSTARTBEAT:{beats[chorus_lines[0]]}')
    out.append(f'#MEDLEYENDBEAT:{beats[chorus_lines[-1]] + 4}')
    out.extend(body)
    with open(path, 'w') as f:
        f.write('\n'.join(out) + '\n')


class EndToEndTest(unittest.TestCase):

    def test_txt_to_solo_and_duet_charts(self):
        with tempfile.TemporaryDirectory() as tmp:
            txt_path = os.path.join(tmp, 'test.txt')
            write_ultrastar_txt(txt_path, 10, chorus_lines=(4, 5))
            sing_it = U.main(txt_path, song_duration=60.0, pitch_corr=0, s='test',
                             directory=tmp, output_type=U.XML, ignore_medley=False)
            self.assertTrue(os.path.isfile(os.path.join(tmp, 'test.vxla')))
            self.assertTrue(U.write_duet_vxla_file(sing_it, 'test_duet.vxla', tmp, auto_duet_for_solo=True))
            root, layers, iv = layers_of(os.path.join(tmp, 'test_duet.vxla'))
        self.assertEqual(list(layers), DUET_LAYERS)
        self.assertTrue(len(iv['notes']) and len(iv['notes2']))
        chorus_notes = {(n["t1"], n["t2"]) for n in sing_it["notes"]
                        if any(s["t1"] <= (n["t1"] + n["t2"]) / 2 <= s["t2"] for s in sing_it["structure"])}
        self.assertTrue(chorus_notes)
        p1 = {(a, b) for a, b, _ in iv['notes']}
        p2 = {(a, b) for a, b, _ in iv['notes2']}
        self.assertTrue(chorus_notes <= p1 & p2)

    def test_chart_longer_than_the_audio_has_no_invalid_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            txt_path = os.path.join(tmp, 'test.txt')
            write_ultrastar_txt(txt_path, 10, chorus_lines=(4, 5))
            sing_it = U.main(txt_path, song_duration=1.0, pitch_corr=0, s='test',
                             directory=tmp, output_type=U.JSON, ignore_medley=False)
        pages = sing_it["pages"]
        self.assertTrue(pages)
        for page in pages:
            self.assertLess(page["t1"], page["t2"])

    def test_repeated_page_break_does_not_make_an_empty_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            txt_path = os.path.join(tmp, 'test.txt')
            with open(txt_path, 'w') as f:
                f.write('\n'.join(['#TITLE:T', '#ARTIST:A', '#BPM:120', '#GAP:0',
                                   '#MEDLEYSTARTBEAT:0', '#MEDLEYENDBEAT:4',
                                   ': 0 2 1 hello', ': 2 2 1 world', '- 4', '- 4', '- 2',
                                   ': 4 2 1 again', 'E']) + '\n')
            sing_it = U.main(txt_path, song_duration=30.0, pitch_corr=0, s='t',
                             directory=tmp, output_type=U.JSON, ignore_medley=False)
        pages = sing_it["pages"]
        self.assertTrue(pages)
        for page in pages:
            self.assertLess(page["t1"], page["t2"])
        self.assertEqual(pages[-1]["t2"], 30.0)

    def test_txt_without_end_line_still_gets_a_page_for_the_last_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            txt_path = os.path.join(tmp, 'test.txt')
            with open(txt_path, 'w') as f:
                f.write('\n'.join(['#TITLE:T', '#ARTIST:A', '#BPM:120', '#GAP:0',
                                   '#MEDLEYSTARTBEAT:0', '#MEDLEYENDBEAT:4',
                                   ': 0 2 1 hello', ': 2 2 1 world', '- 4',
                                   ': 4 2 1 again', ': 6 2 1 end']) + '\n')
            sing_it = U.main(txt_path, song_duration=30.0, pitch_corr=0, s='t',
                             directory=tmp, output_type=U.JSON, ignore_medley=False)
        pages = sing_it['pages']
        self.assertTrue(pages)
        self.assertEqual(pages[-1]['t2'], 30.0)
        for note in sing_it['notes']:
            self.assertTrue(any(p['t1'] <= note['t1'] and note['t2'] <= p['t2'] for p in pages))

    def test_page_break_after_the_end_line_does_not_nest_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            txt_path = os.path.join(tmp, 'test.txt')
            with open(txt_path, 'w') as f:
                f.write('\n'.join(['#TITLE:T', '#ARTIST:A', '#BPM:120', '#GAP:0',
                                   '#MEDLEYSTARTBEAT:0', '#MEDLEYENDBEAT:4',
                                   ': 0 2 1 hello', ': 2 2 1 world', 'E', '- 8',
                                   ': 8 2 1 again']) + '\n')
            sing_it = U.main(txt_path, song_duration=30.0, pitch_corr=0, s='t',
                             directory=tmp, output_type=U.JSON, ignore_medley=False)
        pages = sing_it['pages']
        for page in pages:
            self.assertLess(page['t1'], page['t2'])
        for first, second in zip(pages, pages[1:]):
            self.assertEqual(first['t2'], second['t1'])
        for note in sing_it['notes']:
            self.assertTrue(any(p['t1'] <= note['t1'] and note['t2'] <= p['t2'] for p in pages))

    def test_txt_without_break_lines_has_pages_covering_the_song(self):
        with tempfile.TemporaryDirectory() as tmp:
            txt_path = os.path.join(tmp, 'test.txt')
            with open(txt_path, 'w') as f:
                f.write('\n'.join(['#TITLE:T', '#ARTIST:A', '#BPM:120', '#GAP:0',
                                   '#MEDLEYSTARTBEAT:0', '#MEDLEYENDBEAT:4',
                                   ': 0 2 1 hello', ': 2 2 1 world', ': 4 2 1 again']) + '\n')
            sing_it = U.main(txt_path, song_duration=30.0, pitch_corr=0, s='t',
                             directory=tmp, output_type=U.JSON, ignore_medley=False)
        pages = sing_it['pages']
        self.assertTrue(pages)
        self.assertEqual(pages[0]['t1'], 0.0)
        self.assertEqual(pages[-1]['t2'], 30.0)
        for note in sing_it['notes']:
            self.assertTrue(any(p['t1'] <= note['t1'] and note['t2'] <= p['t2'] for p in pages))

    def test_txt_to_modern_solo_and_feat_charts(self):
        with tempfile.TemporaryDirectory() as tmp:
            txt_path = os.path.join(tmp, 'test.txt')
            write_ultrastar_txt(txt_path, 10, chorus_lines=(4, 5))
            sing_it = U.main(txt_path, song_duration=60.0, pitch_corr=0, s='test',
                             directory=tmp, output_type=U.JSON, ignore_medley=False)
            self.assertTrue(U.write_feat_vxla_file(sing_it, 'test_feat.vxla', tmp, auto_duet_for_solo=True))
            _, solo_layers, solo_iv = layers_of(os.path.join(tmp, 'test.vxla'))
            _, feat_layers, feat_iv = layers_of(os.path.join(tmp, 'test_feat.vxla'))
        self.assertEqual(list(solo_layers), MODERN_SOLO_LAYERS)
        self.assertEqual(list(feat_layers), MODERN_FEAT_LAYERS)
        self.assertEqual(len(solo_iv['lyrics']), len(solo_iv['notes_full']))
        self.assertEqual(len(feat_iv['lyrics']), len(feat_iv['notes_full']))
        self.assertEqual(len(feat_iv['lyrics2']), len(feat_iv['notes2_full']))
        p1 = {(a, b) for a, b, _ in feat_iv['notes_full']}
        p2 = {(a, b) for a, b, _ in feat_iv['notes2_full']}
        self.assertEqual(p1 | p2, {(r3(n["t1"]), r3(n["t2"])) for n in sing_it["notes"]})


@unittest.skipUnless(os.path.exists(RETAIL_DUET), 'retail reference chart not available')
class RetailReferenceTest(unittest.TestCase):

    def test_retail_duet_chart_matches_our_layout(self):
        root, layers, iv = layers_of(RETAIL_DUET)
        self.assertEqual(root.get('version'), '2.0')
        self.assertEqual(list(layers), DUET_LAYERS)
        self.assertEqual(len(iv['lyrics_cut']), len(iv['notes']))
        self.assertEqual(len(iv['lyrics2_cut']), len(iv['notes2']))
        self.assertEqual([(a, b) for a, b, _ in iv['pages']],
                         [(a, b) for a, b, _ in iv['pages2']])
        for name in ('notes', 'notes2'):
            self.assertEqual([a for a, _, _ in iv[name]], sorted(a for a, _, _ in iv[name]))
            for (a, b, _), (c, _, _) in zip(iv[name], iv[name][1:]):
                self.assertLessEqual(b, c + 1e-9)


if __name__ == '__main__':
    unittest.main()
