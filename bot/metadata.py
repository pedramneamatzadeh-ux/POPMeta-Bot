"""Index uploader metadata and count registered episodes per season and quality."""

def _group_key(row):
    """Parts are included in the same season; each quality is independent."""
    name = str(row.get('anime_name') or '').strip().casefold()
    quality = str(row.get('quality') or '').strip().casefold()
    if not name or not quality:
        return None
    return (name, str(row.get('season_num') or '').strip().casefold(),
            str(row.get('anime_type') or '').strip().casefold(), quality)


def _valid_episodes(row):
    episodes = row.get('episodes')
    return (row.get('episodes_parse_ok') is True and isinstance(episodes, list)
            and bool(episodes) and all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in episodes))


def source_for_record(row):
    # The API documents a boolean; missing/invalid data must not be guessed.
    value = row.get('is_bluray')
    if value is True or (type(value) is int and value == 1): return 'Blu-ray'
    if value is False or (type(value) is int and value == 0): return 'WEB-DL'
    return ''


def index_records(records, chat):
    result, conflicts = {}, set()
    # Sum unique episode numbers, not the largest endpoint and not repeated ranges.
    totals, invalid_groups = {}, set()
    for r in records:
        if str(r.get('channel_chat_id')) != str(chat) or r.get('status') != 'active':
            continue
        key = _group_key(r)
        if key is None:
            continue
        if not _valid_episodes(r):
            invalid_groups.add(key)
        else:
            totals.setdefault(key, set()).update(r['episodes'])
    for r in records:
        if str(r.get('channel_chat_id')) != str(chat) or r.get('status') != 'active':
            continue
        ids, episodes = r.get('channel_message_ids'), r.get('episodes')
        if r.get('channel_messages_parse_ok') is not True or not isinstance(ids, list):
            continue
        if any(not isinstance(x, int) or isinstance(x, bool) or x <= 0 for x in ids):
            continue
        valid_episodes = _valid_episodes(r) and len(ids) == len(episodes)
        key = _group_key(r)
        total = str(len(totals[key])) if key in totals and key not in invalid_groups else ''
        for i, mid in enumerate(ids):
            m = {'name': r.get('anime_name') or '', 'season': r.get('season_num') or '',
                 'quality': r.get('quality') or '', 'type': r.get('anime_type') or '',
                 'episode': str(episodes[i]) if valid_episodes else '', 'season_total': total,
                 'part': r.get('part_num') or '', 'source': source_for_record(r)}
            if mid in result and result[mid] != m:
                conflicts.add(mid)
            result[mid] = m
    for mid in conflicts: result.pop(mid, None)
    return result, conflicts

def caption(mid, meta=None):
    m = meta or {}
    raw_type = str(m.get('type') or '').strip()
    types = {'سینمایی': 'Movie', 'فیلم': 'Movie', 'سریالی': 'Series', 'سریال': 'Series', 'ویژه': 'Special'}
    anime_type = types.get(raw_type, raw_type)
    is_movie = anime_type.lower() in ('movie', 'film', 'theatrical')
    def field(key):
        value = m.get(key)
        return str(value).strip() if value is not None and str(value).strip() else '-'
    season = '-' if is_movie else field('season')
    if not is_movie and field('part') != '-': season += ' Part ' + field('part')
    return '\n'.join((f"⛩ Anime Name: {field('name')}", f"🏵 Season: {season}",
        f"✨ Season Episode Count: {'-' if is_movie else field('season_total')}", f"🕯 File Episode: {field('episode')}",
        f"🎥 Quality: {field('quality')}", f"💿 Source: {field('source')}", f"🏷 Type: {anime_type or '-'}", f'🆔 Message ID: {mid}'))
