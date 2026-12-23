import io
import json
import logging
import os
import re
import xml.etree.cElementTree as ET
from difflib import SequenceMatcher
from pathlib import Path
from xml.dom import minidom

import chardet
import requests
import unicodedata
from Levenshtein import distance as levenshtein_distance
from bs4 import BeautifulSoup

XML = 'xml'
JSON = 'json'

DUET_MARKER = re.compile(r'^P\s?[123]$')

logger = logging.getLogger(__name__)

GENIUS_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
}

replacements = {
    "’": "'", "‘": "'", "‚": "'", "‹": "'", "›": "'", "`": "'",
    '“': '"', '”': '"', "„": '"', "«": '"', "»": '"',
    "œ": "oe", "Œ": "OE", "æ": "ae", "Æ": "AE",
    "ﬁ": "fi", "ﬂ": "fl",
    "–": "-", "—": "-", "−": "-",
    "…": "..."
}

def log_debug(msg):
    logger.debug(msg)

def normalize_text(text, keep_accents=False):
    for old, new in replacements.items():
        text = text.replace(old, new)
    if keep_accents:
        return text
    return ''.join(c for c in unicodedata.normalize('NFD', text)
                   if unicodedata.category(c) != 'Mn')

# handle special characters and feats for genius url
def normalize_for_url(text):
    text = text.strip().lower()
    text = text.replace(' with ', ' and ').replace(' feat ', ' and ').replace(' ft ', ' and ').replace(' & ', ' and ')
    text = re.sub(r'[_:@\\\/\s]', '-', text)
    text = re.sub(r'[^\w-]', '', text)
    text = re.sub(r'-+', '-', text)
    text = text.strip('-')
    return text

def detect_encoding(filename):
    # a 4 KB sample missed accents appearing later in the file: decode them with the wrong table
    with open(filename, 'rb') as f:
        rawdata = f.read()
    try:
        rawdata.decode('utf-8-sig')
        return 'utf-8-sig'
    except UnicodeDecodeError:
        pass
    result = chardet.detect(rawdata)
    return result['encoding'] or 'utf-8'

def parse_file(filename):
    data = {
        "notes": [], # represents rows in the txt file
        "is_duet": False,
        "lyrics_map_list": [] # a list of maps, each map contains a full word lyric and a start beat
                              # (lyrics spread over multiple beats are grouped by the starting beat)
    }
    encoding = detect_encoding(filename)
    current_player = 0
    with io.open(filename, "r", encoding=encoding, errors='ignore') as f:
        for line in f:
            line = line.replace('\n', '')
            if line.startswith("#"):
                p = line.split(":", 1)
                if len(p) == 2:
                    # tags are case-insensitive: some txt files write #bpm: instead of #BPM:
                    data[p[0][1:].strip().upper()] = p[1].strip()
                continue
            marker = line.strip().upper()
            if DUET_MARKER.match(marker):
                # UltraStar duets: a P1/P2/P3 line sends every following note to that player (P3: both)
                current_player = int(marker[-1])
                data["is_duet"] = True
                continue
            note_arr = line.split(" ", 4)
            if note_arr[0] in (":", "*", "F", "R", "G") and len(note_arr) < 4:
                continue  # corrupt note line without a pitch
            if len(note_arr) < 5:
                note_arr += [""] * (5 - len(note_arr))  # ': beat length pitch' lines have no lyric
            note_arr.append(current_player)
            data["notes"].append(note_arr)
    return data

def find_refrains(sing_it):
    # Group lyrics by page and find similarity with sequencematcher
    sections = []
    
    if not sing_it["pages"]:
        if sing_it["text"]:
            sing_it["pages"].append({"t1": 0.0, "t2": sing_it["text"][-1]["t2"], "value": ""})
        else:
            return []

    for i, page in enumerate(sing_it["pages"]):
        section_text = ""
        for text_note in sing_it["text"]:
            if text_note["t1"] < page["t2"] and text_note["t2"] > page["t1"]:
                section_text += text_note["value"].replace('-', '').replace('~', '').strip().lower()

        if section_text:
            sections.append({
                "t1": page["t1"],
                "t2": page["t2"],
                "text": section_text.replace(" ", "")
            })

    refrains = []
    MIN_LENGTH = 20 # Verses should have at least 20 characters
    MIN_SEPARATION = 10.0 # Verses should be separate by at least 10 seconds
    MIN_SIMILARITY = 0.85 # Verses should have at least 85% similarity

    for i in range(len(sections)):
        section_a = sections[i]
        
        if len(section_a["text"]) < MIN_LENGTH:
            continue

        for j in range(i + 1, len(sections)):
            section_b = sections[j]

            similarity = SequenceMatcher(None, section_a["text"], section_b["text"]).ratio()

            if similarity >= MIN_SIMILARITY:
                if (section_b["t1"] - section_a["t2"]) > MIN_SEPARATION:
                    refrains.append({"t1": section_a["t1"], "t2": section_a["t2"], "value": "feat"})
                    refrains.append({"t1": section_b["t1"], "t2": section_b["t2"], "value": "feat"})
                    
    unique_refrains = []
    seen_intervals = set()
    for r in refrains:
        interval_key = (round(r["t1"], 3), round(r["t2"], 3))
        if interval_key not in seen_intervals:
            unique_refrains.append(r)
            seen_intervals.add(interval_key)

    unique_refrains.sort(key=lambda x: x["t1"])
    
    return unique_refrains

def merge_intervals(intervals):
    if not intervals: return []
    intervals.sort(key=lambda x: x['t1'])
    merged = []
    current_interval = dict(intervals[0])

    for next_interval in intervals[1:]:
        if round(current_interval['t2'], 3) == round(next_interval['t1'], 3) and current_interval['value'] == next_interval['value']:
            current_interval['t2'] = next_interval['t2']
        else:
            merged.append(current_interval)
            current_interval = dict(next_interval)
    merged.append(current_interval)
    return merged

def map_data(us_data, song_duration, pitch_corr, input_file_name, ignore_medley=False, keep_accents=False):
    sing_it = {"text": [], "notes": [], "pages": [], "structure": [],
               "is_duet": bool(us_data.get("is_duet")), "language": _vxla_language(us_data)}
    bpm = float(us_data["BPM"].replace(',', '.'))
    if "GAP" in us_data:
        gap = float(us_data["GAP"].replace(',', '.')) / 1000
    else:
        gap = 0.0
    video_gap = 0.0
    if "VIDEOGAP" in us_data:
        # how many seconds the song is out of sync with the video
        #  positive - video starts before the song, the song will have silence added to the beginning
        #  negative - video starts after the song, the song will be trimmed at the start
        video_gap = float(us_data["VIDEOGAP"].replace(',', '.'))

    last_page = 0.0
    last_note_end = 0.0
    end = 1
    previous_line = []
    
    for note in us_data["notes"]:
        if note[0] in [':', '*', 'F', 'R', 'G']:
            start = float(note[1]) * 60 / bpm / 4 + gap + video_gap
            end = start + float(note[2]) * 60 / bpm / 4
            last_note_end = end
            lyric_text = normalize_text(note[4], keep_accents=keep_accents) if len(note) > 4 else ""
            
            if lyric_text.strip() != "~": # if the lyric is just a tilde, don't add it to on-screen lyrics
                final_lyric = lyric_text.replace('~', '') # tildes in the middle of bottom lyrics are ugly
                sing_it["text"].append({"t1": start, "t2": end, "value": final_lyric})

                previous_word_ended_with_space = False
                if us_data['lyrics_map_list']:
                    previous_word_ended_with_space = us_data['lyrics_map_list'][-1]['lyrics'].endswith(" ")

                is_new_word = (
                    len(us_data['lyrics_map_list']) == 0 or 
                    lyric_text.startswith(" ") or 
                    (len(previous_line) > 0 and previous_line[0] in ['-']) or
                    previous_word_ended_with_space 
                )

                if is_new_word:
                    us_data['lyrics_map_list'].append({
                        'start_beat': int(note[1]),
                        'end_beat': int(note[1]) + int(note[2]),
                        'lyrics': lyric_text
                    })
                else:
                    if us_data['lyrics_map_list']:
                    # concatenate with previous lyric text
                    # (the word starts without a space and the previous line wasn't a page break)
                        us_data['lyrics_map_list'][-1]['lyrics'] += lyric_text
                        us_data['lyrics_map_list'][-1]['end_beat'] = int(note[1]) + int(note[2])
                
                previous_line = note
            else:
                final_lyric = "-"
                
                if " " in lyric_text and us_data['lyrics_map_list']:
                    if not us_data['lyrics_map_list'][-1]['lyrics'].endswith(" "):
                        us_data['lyrics_map_list'][-1]['lyrics'] += " "
                # the space of a held note (~ ) ends the word in the shown lyrics too
                if " " in lyric_text and sing_it["text"] and not sing_it["text"][-1]["value"].endswith(" "):
                    sing_it["text"][-1]["value"] += " "
                previous_line = note

            pitch = int(note[3])
            note_type = note[0]
            if note_type in ["R", "F"]: full_note = f"#p1#.{final_lyric}"
            elif note_type == "G": full_note = f"#p1#.{final_lyric}#g5"
            elif note_type == "*": full_note = f"#p{pitch + pitch_corr}#.{final_lyric}#g5"
            else: full_note = f"#p{pitch + pitch_corr}#.{final_lyric}"
            
            player = 0
            if len(note) > 5:
                try:
                    player = int(note[5])
                except (TypeError, ValueError):
                    player = 0
            sing_it["notes"].append({"t1": start, "t2": end, "value": full_note, "player": player})

        elif note[0] == "-":
            start = last_page
            end = float(note[1]) * 60 / bpm / 4 + gap + video_gap
            # a repeated or backwards break line would make a page with no time (t2 <= t1),
            # the kind of page that freezes the game's lyrics and note bars
            if round(end, 3) > round(last_page, 3):
                sing_it["pages"].append({"t1": start, "t2": end, "value": ""})
                last_page = end
            
            # add a space to the end of the previous lyric (ultrastar lyrics omit a space along page breaks)
            if us_data['lyrics_map_list'] and not us_data['lyrics_map_list'][-1]['lyrics'].endswith(" "):
                us_data['lyrics_map_list'][-1]['lyrics'] += " "
            
            previous_line = note

        elif note[0] == "E":
            # pages are closed after the loop, with or without this line
            pass

    # close the chart after the last note: the last notes need a page and the last page
    # runs to the end of the audio, also when the txt has no E line
    if round(last_note_end, 3) > round(last_page, 3):
        sing_it["pages"].append({"t1": last_page, "t2": last_note_end, "value": ""})
        last_page = last_note_end
    if round(song_duration, 3) > round(last_page, 3):
        sing_it["pages"].append({"t1": last_page, "t2": song_duration, "value": ""})

    log_debug("--- Analyzing Structure ---")
    choruses = []
    
    has_medley = 'MEDLEYSTARTBEAT' in us_data and 'MEDLEYENDBEAT' in us_data
    
    if has_medley and not ignore_medley:
        log_debug("Using MEDLEY tags from ultrastar file.")
        m_start = int(us_data['MEDLEYSTARTBEAT'])
        m_end = int(us_data['MEDLEYENDBEAT'])
        chorus_txt = get_lyrics_for_beat_range(us_data['lyrics_map_list'], m_start, m_end)
        choruses = [chorus_txt] * 5
    else:
        if has_medley and ignore_medley:
            log_debug("Tags MEDLEY ignoradas (Argument --no-medley activated).")
        artist = us_data.get('ARTIST', '')
        title = us_data.get('TITLE', '')
        choruses = genius_get_choruses(input_file_name, artist=artist, title=title)

    if choruses:
        matched = match_choruses_to_beats(us_data['lyrics_map_list'], choruses, similarity_threshold=0.7)
        for m in matched:
            sing_it['structure'].append({
                't1': float(m['start_beat']) * 60 / bpm / 4 + gap + video_gap,
                't2': float(m['end_beat']) * 60 / bpm / 4 + gap + video_gap,
                'value': 'feat'
            })

    if not sing_it['structure']:
        log_debug("!!! ALERT !!! Fallback to automatic chorus detection.")
        auto = find_refrains(sing_it)
        sing_it["structure"] = merge_intervals(auto)
        log_debug(f"Automated detection: {len(sing_it['structure'])} segments.")
    else:
        log_debug(f"Sucess Genius/Medley: {len(sing_it['structure'])} segments created.")

# adds #g5 to all notes within chorus segments
    if sing_it["structure"]:
        for note in sing_it["notes"]:
            if "#g5" in note["value"]:
                continue

            note_midpoint = note["t1"] + (note["t2"] - note["t1"]) / 2
            
            for section in sing_it["structure"]:
                if section["t1"] <= note_midpoint <= section["t2"]:
                    note["value"] += "#g5"
                    break

    return sing_it

def get_lyrics_for_beat_range(lyrics_map_list, start_beat, end_beat):
    return ''.join([l['lyrics'] for l in lyrics_map_list if start_beat <= l['start_beat'] <= end_beat])

def clean_artist_name(artist):
    text = artist.lower()
    separators = [' feat', ' ft.', ' ft ', ' with ', ' & ', ' vs ', ',']
    for sep in separators:
        if sep in text:
            text = text.split(sep)[0]
    return text.strip()

def genius_search_for_correct_path(artist, title):
    primary_artist = clean_artist_name(artist)
    clean_title = title.split('(')[0].strip() # Remove (Live), (Remix)
    
    queries_to_try = [
        f"{primary_artist} {clean_title}",  # 1. Try main artist + song
        clean_title,                         # 2. Try song
        f"{artist} {title}"                     # 3. Try original names
    ]
    
    queries_to_try = list(dict.fromkeys(queries_to_try))

    for query in queries_to_try:
        log_debug(f"Attempting search to Genius API: '{query}'")
        try:
            resp = requests.get("https://genius.com/api/search/multi", params={'q': query}, headers=GENIUS_HEADERS, timeout=10)
            if resp.status_code == 200:
                data = resp.json()
                for section in data.get('response', {}).get('sections', []):
                    if section['type'] == 'song':
                        for hit in section.get('hits', []):
                            result = hit['result']
                            
                            hit_title = normalize_text(result['title']).lower()
                            hit_artist = normalize_text(result['primary_artist']['name']).lower()
                            
                            target_title = normalize_text(clean_title).lower()
                            target_artist_full = normalize_text(artist).lower()
                            target_artist_clean = normalize_text(primary_artist).lower()

                            # Validate name match with search results
                            
                            title_match = (target_title in hit_title) or (hit_title in target_title)
                            
                            artist_match = (hit_artist in target_artist_full) or \
                                           (target_artist_clean in hit_artist)
                            
                            is_trash = "deleted" in hit_artist or "tracklist" in hit_title

                            if title_match and artist_match and not is_trash:
                                log_debug(f"Match Confirmed: '{result['full_title']}'")
                                return "https://genius.com" + result['path']
                                
        except Exception as e:
            error_msg = f"Could not find '{query}': {str(e)}"
            log_debug(error_msg)
            logging.error(error_msg)
            continue
            
    log_debug("No song matches found on Genius.")
    return None

def genius_get_choruses(input_file_name, artist=None, title=None, use_cache=True):
    input_path = Path(input_file_name)
    cache_file = input_path.parent / f"{input_path.stem}_genius_cache.json"

# International chorus terms
    terms = [
        'Chorus', 'Refrain', 'Estribillo', 'Refrão', 'Refrao', 
        'Ritornello', 'Refrein', 'Refren', 'Nakarat', 'Припев', 'サビ'
    ]

    terms_pattern = '|'.join(terms)

    if not artist or not title:
        parts = input_path.stem.split(' - ')
        if len(parts) >= 2:
            artist = parts[0]
            title = parts[1]
        else:
            artist = ""
            title = input_path.stem

    log_debug(f"Genius Processing: {artist} - {title}")
    
    if use_cache and cache_file.exists():
        try:
            with open(cache_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
                return data['choruses']
        except: pass

    urls_to_try = []
    
    url_artist_full = normalize_for_url(artist)
    url_title = normalize_for_url(title)
    urls_to_try.append(f'https://genius.com/{url_artist_full}-{url_title}-lyrics')
    
    primary_artist = clean_artist_name(artist)
    if primary_artist != artist.lower():
        url_artist_clean = normalize_for_url(primary_artist)
        urls_to_try.append(f'https://genius.com/{url_artist_clean}-{url_title}-lyrics')

    urls_to_try = list(dict.fromkeys(urls_to_try))

    final_response = None
    found_url = None

    for url in urls_to_try:
        log_debug(f"Testing direct URL: {url}")
        try:
            resp = requests.get(url, headers=GENIUS_HEADERS, timeout=5)
            if resp.status_code == 200:
                final_response = resp
                found_url = url
                break
        except: continue

    if not final_response or final_response.status_code != 200:
        log_debug("Direct URL failed. Attempting title search...")
        api_url = genius_search_for_correct_path(artist, title)
        if api_url:
            try:
                final_response = requests.get(api_url, headers=GENIUS_HEADERS, timeout=10)
                found_url = api_url
            except Exception as e:
                logging.error(f"Error connecting to Genius API URL ({api_url}): {e}")
    
    if not final_response or final_response.status_code != 200:
        logging.warning(f"Genius search failed for '{artist} - {title}'. Chorus data not downloaded")
        return []

    soup = BeautifulSoup(final_response.content, 'html.parser')
    lyrics_divs = soup.find_all('div', class_=lambda x: x and x.startswith('Lyrics__Container'))
    
    lyrics = ""
    for div in lyrics_divs:
        for excluded in div.find_all(['script', 'style', 'button']):
            excluded.decompose()
        lyrics += div.get_text(separator="\n")

    choruses = []
    pattern = rf'\[(?:{terms_pattern})(?:[:\s][^\]]*?)?\](.*?)(?=\[(?!{terms_pattern})|\Z)'
    matches = re.findall(pattern, lyrics, re.DOTALL | re.IGNORECASE | re.UNICODE)
    
    for m in matches:
        clean_m = m.strip()
        if len(clean_m) > 10:
            choruses.append(clean_m)

    with open(cache_file, 'w', encoding='utf-8') as f:
        json.dump({'url': found_url, 'choruses': choruses}, f, indent=2, ensure_ascii=False)
        
    return choruses

def recover_repeats_from_txt(lyrics_map_list, matched_choruses):
    words = [l['lyrics'].lower().strip() for l in lyrics_map_list]
    new_matches = []
    
    confirmed_texts = []
    for m in matched_choruses:
        start_idx = next((i for i, l in enumerate(lyrics_map_list) if l['start_beat'] == m['start_beat']), 0)
        end_idx = next((i for i, l in enumerate(lyrics_map_list) if l['end_beat'] == m['end_beat']), len(lyrics_map_list)-1)
        
        segment_text = ' '.join(words[start_idx:end_idx+1])
        clean_segment = re.sub(r'[^\w\s]', '', segment_text)
        
        if len(clean_segment) > 20: 
            confirmed_texts.append(clean_segment)

    for target_text in confirmed_texts:
        target_len = len(target_text.split()) # contagem aproximada de palavras
        target_clean = target_text.replace(' ', '')
        
        for win_size in range(max(1, target_len - 2), target_len + 3):
             if win_size > len(words): continue
             
             for i in range(len(words) - win_size + 1):
                window_text = ''.join(words[i:i+win_size])
                window_clean = re.sub(r'[^\w\s]', '', window_text)
                
                if abs(len(target_clean) - len(window_clean)) > len(target_clean) * 0.2: continue
                
                if SequenceMatcher(None, target_clean, window_clean).ratio() > 0.90:
                    match_data = {
                        'start_beat': lyrics_map_list[i]['start_beat'],
                        'end_beat': lyrics_map_list[i+win_size-1]['end_beat']
                    }
                    
                    overlap = False
                    all_existing = matched_choruses + new_matches
                    for existing in all_existing:
                        if not (match_data['end_beat'] < existing['start_beat'] or match_data['start_beat'] > existing['end_beat']):
                            overlap = True
                            break
                    
                    if not overlap:
                        new_matches.append(match_data)

    return new_matches

def match_choruses_to_beats(lyrics_map_list, genius_choruses, similarity_threshold=0.7):
    matched_choruses = []
    used_ranges = []
    
    words = [l['lyrics'].lower().strip() for l in lyrics_map_list]

    for chorus_text in genius_choruses:
        chorus_text_clean = re.sub(r'[\(\[\]\)]', ' ', chorus_text)
        chorus_clean = re.sub(r'[^\w\s]', '', chorus_text_clean.lower())
        c_len = len(chorus_clean.split())
        best_match = None
        best_sim = 0

        for win_size in range(max(1, c_len - 5), c_len + 5):
            if win_size > len(words): continue
            
            for i in range(len(words) - win_size + 1):
                win_text = ' '.join(words[i:i + win_size])
                win_clean = re.sub(r'[^\w\s]', '', win_text)
                
                if abs(len(chorus_clean) - len(win_clean)) > len(chorus_clean) * 0.4: continue
                
                dist = levenshtein_distance(chorus_clean, win_clean)
                sim = 1 - (dist / max(len(chorus_clean), len(win_clean)))

                if sim > best_sim:
                    beats = word_positions_to_beats(lyrics_map_list, i, i + win_size)
                    if beats:
                        overlaps = any(not (beats['end_beat'] < u['start_beat'] or beats['start_beat'] > u['end_beat']) for u in used_ranges)
                        if not overlaps:
                            best_sim = sim
                            best_match = {'beats': beats, 'sim': sim, 'txt': win_text}

        if best_match and best_match['sim'] >= similarity_threshold:
            log_debug(f"MATCH: {best_match['sim']:.2f} | TXT: {best_match['txt'][:30]}...")
            matched_choruses.append({
                'start_beat': best_match['beats']['start_beat'],
                'end_beat': best_match['beats']['end_beat']
            })
            used_ranges.append(best_match['beats'])

    if matched_choruses:
        repeats = recover_repeats_from_txt(lyrics_map_list, matched_choruses)
        matched_choruses.extend(repeats)
            
    return matched_choruses

def word_positions_to_beats(lyrics_map_list, start_word, end_word):
    if start_word < len(lyrics_map_list) and end_word <= len(lyrics_map_list):
        return {
            'start_beat': lyrics_map_list[start_word]['start_beat'],
            'end_beat': lyrics_map_list[end_word-1]['end_beat']
        }
    return None

def write_intervals(interval_arr, parent):
    for interval in interval_arr:
        ET.SubElement(parent, "Interval",
                      t1="{0:.3f}".format(interval["t1"]), t2="{0:.3f}".format(interval["t2"]),
                      value=str(interval["value"]))

def write_metadata_file(us_data, songname):
    root = ET.Element("DLCSong")
    root.set("xmlns:xsi", "http://www.w3.org/2001/XMLSchema-instance")
    root.set("xmlns:xsd", "http://www.w3.org/2001/XMLSchema")
    ET.SubElement(root, "Genre").text = us_data.get("GENRE", "Rock")
    ET.SubElement(root, "Id").text = songname
    ET.SubElement(root, "Uid").text = "160"
    ET.SubElement(root, "Artist").text = us_data.get("ARTIST", "Unknown")
    ET.SubElement(root, "Title").text = us_data.get("TITLE", "Unknown")
    ET.SubElement(root, "Year").text = us_data.get("YEAR", "2000")
    ET.SubElement(root, "Ratio").text = "Ratio_16_9"
    ET.SubElement(root, "Difficulty").text = "Difficulty0"
    ET.SubElement(root, "Feat")
    ET.SubElement(root, "Line1").text = us_data.get("ARTIST", "Unknown")
    ET.SubElement(root, "Line2")
    xmlstr = minidom.parseString(ET.tostring(root)).toprettyxml(
        encoding="utf-8", indent="\t").decode('utf-8')
    xmlbin = xmlstr.replace('\n', '\r\n').encode('utf-8-sig')
    with open("titleid/romfs/" + songname + "_meta.xml", "wb") as f:
        f.write(xmlbin)


VXLA_LEGACY_VERSION = '2.0'
VXLA_MODERN_VERSION = '3.0'
GOLDEN_NOTE_VALUE = '5'

# Duet auto-split: one singer keeps going until a pause longer than
# DUET_PHRASE_GAP_FACTOR times the song's short line gaps (at least
# DUET_MIN_PHRASE_GAP seconds) or until DUET_MAX_BLOCK_LINES lines, the way
# the retail duet chart trades blocks of one to four lines.
DUET_MAX_BLOCK_LINES = 4
DUET_MIN_PHRASE_GAP = 1.0
DUET_PHRASE_GAP_FACTOR = 1.5


def _split_golden_notes(notes):
    """Let's Sing 2022/2023 read golden notes from their own layer, not from a #g5 suffix."""
    plain, golden = [], []
    for note in notes:
        if note["value"].endswith("#g5"):
            bare = note["value"][:-len("#g5")]
            plain.append({"t1": note["t1"], "t2": note["t2"], "value": bare,
                          "player": note.get("player", 0)})
            golden.append({"t1": note["t1"], "t2": note["t2"], "value": bare,
                           "player": note.get("player", 0)})
        else:
            plain.append(note)
    return plain, golden


def _legacy_note_pitch(value):
    match = re.match(r"#p(\d+)#", value)
    return match.group(1) if match else "1"


def _note_lyric(value):
    parts = value.split(".", 1)
    lyric = parts[1] if len(parts) == 2 else ""
    return lyric[:-len("#g5")] if lyric.endswith("#g5") else lyric


def _write_legacy_vxla_file(sing_it, song_duration):
    # Layout taken from a real Let's Sing 2022 chart: vxla 2.0, every layer carries
    # units/description, structure covers the whole song, one challenge section, no
    # shortversion and golden notes with value "5".
    root = ET.Element("AnnotationFile", version=VXLA_LEGACY_VERSION)
    notes, golden_notes = _split_golden_notes(sing_it["notes"])

    def layer(name, datatype="STRING"):
        return ET.SubElement(root, "IntervalLayer", datatype=datatype, name=name,
                             units="", description="")

    doc = layer("structure")
    ET.SubElement(doc, "Interval", t1="2.000", t2="3.000", value="couplet1")
    ET.SubElement(doc, "Interval", t1="3.000", t2="{0:.3f}".format(song_duration), value="refrain")

    doc = layer("challenge")
    challenge_start = notes[0]["t1"] if notes else 0.0
    challenge_end = max(n["t2"] for n in notes) if notes else song_duration
    ET.SubElement(doc, "Interval", t1="{0:.3f}".format(challenge_start),
                  t2="{0:.3f}".format(challenge_end), value="")

    doc = layer("pages")
    write_intervals(sing_it["pages"], doc)

    # 2022 pairs notes[i] with lyrics_cut[i]: same count and timings or it crashes on load.
    legacy_lyrics = [{"t1": n["t1"], "t2": n["t2"], "value": _note_lyric(n["value"])} for n in notes]

    doc = layer("lyrics")
    write_intervals(legacy_lyrics, doc)

    doc = layer("lyrics_cut")
    write_intervals(legacy_lyrics, doc)

    doc = layer("notes", "UINT8")
    write_intervals([{"t1": n["t1"], "t2": n["t2"], "value": _legacy_note_pitch(n["value"])} for n in notes], doc)

    doc = layer("notes_golden", "UINT8")
    write_intervals([{"t1": n["t1"], "t2": n["t2"], "value": GOLDEN_NOTE_VALUE} for n in golden_notes], doc)
    return root


VXLA_LANGUAGE_ALIASES = {'english': 'english', 'spanish': 'spanish', 'español': 'spanish', 'espanol': 'spanish',
                         'french': 'french', 'français': 'french', 'francais': 'french',
                         'german': 'german', 'deutsch': 'german', 'korean': 'korean'}


def _vxla_language(us_data):
    """language layer of the 2024+ charts: the txt LANGUAGE tag, english when missing."""
    raw = str(us_data.get('LANGUAGE', '') or '').strip().lower()
    for alias, language in VXLA_LANGUAGE_ALIASES.items():
        if alias in raw:
            return language
    return 'english'


def _modern_segments(sing_it):
    """segments layer of the 2024+ charts: the whole song as feat/'' parts cut at page starts.

    The official charts sing the 'feat' (chorus) parts together and trade the others: a page
    belongs to a chorus when its middle falls inside sing_it['structure'].
    """
    chorus = sing_it.get("structure") or []
    segments = []
    for page in sing_it["pages"]:
        middle = page["t1"] + (page["t2"] - page["t1"]) / 2
        value = "feat" if any(s["t1"] <= middle <= s["t2"] for s in chorus) else ""
        if segments and segments[-1]["value"] == value:
            segments[-1]["t2"] = page["t2"]
        else:
            segments.append({"t1": page["t1"], "t2": page["t2"], "value": value})
    return segments


def _modern_note_value(value):
    """notes_full syllable without the UltraStar word spacing, golden suffix kept."""
    match = re.match(r"#p(\d+)#\.(.*?)(#g5)?$", value)
    if not match:
        return value
    pitch, lyric, golden = match.groups()
    return "#p{0}#.{1}{2}".format(pitch, lyric.strip(), golden or "")


def _chart_text(sing_it, notes):
    """lyrics (text) entries of some notes: holds ('~') are not part of the chart text."""
    spans = {(n["t1"], n["t2"]) for n in notes}
    return [t for t in sing_it["text"] if (t["t1"], t["t2"]) in spans]


def _write_modern_vxla_file(sing_it, song_duration):
    # 2024+ layout of the retail charts: segments, pages, lyrics (text) and notes_full
    root = ET.Element("AnnotationFile", version=VXLA_MODERN_VERSION)

    doc = ET.SubElement(root, "IntervalLayer", datatype="STRING", name="segments")
    write_intervals(_modern_segments(sing_it), doc)

    doc = ET.SubElement(root, "IntervalLayer", datatype="STRING", name="pages")
    write_intervals(sing_it["pages"], doc)

    doc = ET.SubElement(root, "IntervalLayer", datatype="STRING", name="lyrics")
    write_intervals(sing_it["text"], doc)

    doc = ET.SubElement(root, "IntervalLayer", datatype="STRING", name="notes_full")
    write_intervals([{"t1": n["t1"], "t2": n["t2"], "value": _modern_note_value(n["value"])}
                     for n in sing_it["notes"]], doc)

    doc = ET.SubElement(root, "IntervalLayer", datatype="STRING", name="language")
    ET.SubElement(doc, "Interval", t1="0.000", t2="{0:.3f}".format(song_duration),
                  value=sing_it.get("language") or "english")
    return root


def _save_modern_root(root, filename, directory):
    # UTF-8 with declaration and tab indentation, same as the 3.0 charts
    if hasattr(ET, "indent"):
        ET.indent(root, space="\t", level=0)
    xmlstr = ET.tostring(root, encoding="UTF-8", xml_declaration=False).decode("utf-8")
    with open(os.path.join(directory, filename), "w", encoding="utf-8", newline="\r\n") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n')
        f.write(xmlstr)


def _save_legacy_root(root, filename, directory):
    xmlstr = minidom.parseString(ET.tostring(root)).toprettyxml(encoding="ISO-8859-1", indent="\t")
    xmlstr = xmlstr.decode("ISO-8859-1")
    xmlstr = re.sub(r'(</IntervalLayer>)', r'\1\n', xmlstr)
    xmlstr = re.sub(r'(value="[^"]*")\/>', r'\1 />', xmlstr)
    # same header comments and CRLF line endings as the retail charts
    head, sep, body = xmlstr.partition("?>")
    xmlstr = (head + sep
              + "\n<!-- This is a Voxler annotation file automatically generated -->"
              + "\n<!-- by the Voxler Annotation Library VAL -->\n" + body)
    xmlstr = xmlstr.replace("\r\n", "\n").replace("\n", "\r\n")

    with open(os.path.join(directory, filename), "wb") as f:
        f.write(xmlstr.encode("ISO-8859-1", errors='xmlcharrefreplace'))


def _auto_split_duet(sing_it):
    """Retail duet charts sing the chorus together and trade the rest in blocks of lines.

    A txt without P1/P2 markers gets the same layout: the notes inside the detected
    chorus segments (sing_it["structure"]) go to both singers, and the remaining lines
    are grouped into blocks that alternate between the singers. A block ends at a pause
    longer than the song's usual gap between lines, or after DUET_MAX_BLOCK_LINES lines,
    so a singer takes a whole stanza or a single phrase like in the retail charts. Golden
    notes are only a score bonus, so they are not used here to find the chorus.
    """
    pages = sing_it["pages"]
    chorus = sing_it.get("structure") or []

    lines = []
    page = 0
    for note in sing_it["notes"]:
        while page < len(pages) and note["t1"] >= pages[page]["t2"]:
            page += 1
        if not lines or lines[-1]["page"] != page:
            lines.append({"page": page, "notes": [], "sung": []})
        middle = note["t1"] + (note["t2"] - note["t1"]) / 2
        in_chorus = any(section["t1"] <= middle <= section["t2"] for section in chorus)
        lines[-1]["notes"].append((note, in_chorus))
        if not in_chorus:
            lines[-1]["sung"].append(note)

    sung_lines = [line for line in lines if line["sung"]]
    gaps = [max(0.0, min(n["t1"] for n in nxt["sung"]) - max(n["t2"] for n in prev["sung"]))
            for prev, nxt in zip(sung_lines, sung_lines[1:])]
    phrase_gap = DUET_MIN_PHRASE_GAP
    if len(gaps) >= 4:
        phrase_gap = max(DUET_MIN_PHRASE_GAP,
                         DUET_PHRASE_GAP_FACTOR * sorted(gaps)[len(gaps) // 4])

    blocks = []
    block = []
    for index, line in enumerate(sung_lines):
        if block and (len(block) >= DUET_MAX_BLOCK_LINES or gaps[index - 1] >= phrase_gap):
            blocks.append(block)
            block = []
        block.append(line)
    if block:
        blocks.append(block)

    singer = 1
    for block in blocks:
        for line in block:
            line["singer"] = singer
        singer = 1 if singer == 2 else 2

    player_one, player_two = [], []
    for line in lines:
        for note, in_chorus in line["notes"]:
            if in_chorus or line.get("singer") == 1:
                player_one.append(note)
            if in_chorus or line.get("singer") == 2:
                player_two.append(note)
    return player_one, player_two


def _duet_players(sing_it):
    """P1/P2 notes from the txt markers, or the retail-style auto split when a singer is empty."""
    player_one = [n for n in sing_it["notes"] if n.get("player", 0) != 2]
    player_two = [n for n in sing_it["notes"] if n.get("player", 0) in (2, 3)]
    if not player_one or not player_two:
        player_one, player_two = _auto_split_duet(sing_it)
        if not player_two:
            player_two = player_one
    return player_one, player_two


def write_duet_vxla_file(sing_it, filename, directory, auto_duet_for_solo=False):
    """Writes the <song>_duet.vxla chart the game loads in duet mode.

    Duets split the notes by their P1/P2 markers. With auto_duet_for_solo, a txt without
    both singers is split like the retail charts (chorus together, blocks alternating):
    leaving the chart out makes the game crash as soon as duet mode is selected.
    """
    if not sing_it.get("is_duet") and not auto_duet_for_solo:
        return False
    if not sing_it["notes"]:
        return False
    player_one, player_two = _duet_players(sing_it)
    if not player_one:
        return False

    root = ET.Element("AnnotationFile", version=VXLA_LEGACY_VERSION)

    def layer(name, datatype="STRING"):
        return ET.SubElement(root, "IntervalLayer", datatype=datatype, name=name,
                             units="", description="")

    doc = layer("challenge")
    ET.SubElement(doc, "Interval",
                  t1="{0:.3f}".format(min(n["t1"] for n in sing_it["notes"])),
                  t2="{0:.3f}".format(max(n["t2"] for n in sing_it["notes"])), value="")

    doc = layer("pages")
    write_intervals(sing_it["pages"], doc)

    lyrics_one = [{"t1": n["t1"], "t2": n["t2"], "value": _note_lyric(n["value"])} for n in player_one]
    doc = layer("lyrics")
    write_intervals(lyrics_one, doc)

    doc = layer("lyrics_cut")
    write_intervals(lyrics_one, doc)

    doc = layer("notes", "UINT8")
    write_intervals([{"t1": n["t1"], "t2": n["t2"], "value": _legacy_note_pitch(n["value"])}
                     for n in player_one], doc)

    doc = layer("pages2")
    write_intervals(sing_it["pages"], doc)

    lyrics_two = [{"t1": n["t1"], "t2": n["t2"], "value": _note_lyric(n["value"])} for n in player_two]
    doc = layer("lyrics2")
    write_intervals(lyrics_two, doc)

    doc = layer("lyrics2_cut")
    write_intervals(lyrics_two, doc)

    doc = layer("notes2", "UINT8")
    write_intervals([{"t1": n["t1"], "t2": n["t2"], "value": _legacy_note_pitch(n["value"])}
                     for n in player_two], doc)

    _save_legacy_root(root, filename, directory)
    return True


def write_feat_vxla_file(sing_it, filename, directory, auto_duet_for_solo=False, song_duration=None):
    """Writes the <song>_feat.vxla chart the 2024+ games load in duet/feat mode.

    Retail feat charts keep the voices apart: voice 1 is the first singer, voice 2 only has
    the lines voice 1 does not sing, and the chorus ('feat' segments) is sung by both with
    the voice-1 notes, so the singers take turns in the verses.
    """
    if not sing_it.get("is_duet") and not auto_duet_for_solo:
        return False
    if not sing_it["notes"]:
        return False
    player_one, player_two = _duet_players(sing_it)
    if not player_one or not player_two:
        return False
    one_ids = {id(n) for n in player_one}
    voice_two = [n for n in player_two if id(n) not in one_ids]
    if not voice_two:
        voice_two = player_two

    root = ET.Element("AnnotationFile", version=VXLA_MODERN_VERSION)

    doc = ET.SubElement(root, "IntervalLayer", datatype="STRING", name="segments")
    write_intervals(_modern_segments(sing_it), doc)

    doc = ET.SubElement(root, "IntervalLayer", datatype="STRING", name="pages")
    write_intervals(sing_it["pages"], doc)

    doc = ET.SubElement(root, "IntervalLayer", datatype="STRING", name="lyrics")
    write_intervals(_chart_text(sing_it, player_one), doc)

    doc = ET.SubElement(root, "IntervalLayer", datatype="STRING", name="notes_full")
    write_intervals([{"t1": n["t1"], "t2": n["t2"], "value": _modern_note_value(n["value"])}
                     for n in player_one], doc)

    doc = ET.SubElement(root, "IntervalLayer", datatype="STRING", name="pages2")
    write_intervals(sing_it["pages"], doc)

    doc = ET.SubElement(root, "IntervalLayer", datatype="STRING", name="lyrics2")
    write_intervals(_chart_text(sing_it, voice_two), doc)

    doc = ET.SubElement(root, "IntervalLayer", datatype="STRING", name="notes2_full")
    write_intervals([{"t1": n["t1"], "t2": n["t2"], "value": _modern_note_value(n["value"])}
                     for n in voice_two], doc)

    if song_duration is None:
        spans = [n["t2"] for n in sing_it["notes"]] + [p["t2"] for p in sing_it["pages"]]
        song_duration = max(spans) if spans else 0.0
    doc = ET.SubElement(root, "IntervalLayer", datatype="STRING", name="language")
    ET.SubElement(doc, "Interval", t1="0.000", t2="{0:.3f}".format(song_duration),
                  value=sing_it.get("language") or "english")

    _save_modern_root(root, filename, directory)
    return True


def write_vxla_file(sing_it, filename, directory, song_duration, output_type):
    if output_type == XML:
        _save_legacy_root(_write_legacy_vxla_file(sing_it, song_duration), filename, directory)
        return

    _save_modern_root(_write_modern_vxla_file(sing_it, song_duration), filename, directory)

def main(input_file_name, song_duration, pitch_corr=0, s='', directory='', output_type=JSON, ignore_medley=False):
    us_data = parse_file(input_file_name)
    output_file = s if s else re.sub('[^A-Za-z0-9]+', '', us_data.get("TITLE", "Song"))
    
    sing_it = map_data(us_data, song_duration, pitch_corr, input_file_name=input_file_name, ignore_medley=ignore_medley,
                       keep_accents=(output_type == JSON))
    write_vxla_file(sing_it, output_file + '.vxla', directory=directory, song_duration=song_duration, output_type=output_type)
    return sing_it
