"""Transform only unambiguous uploader API records; never guess season totals."""

def index_records(records, chat):
    result, conflicts = {}, set()
    for r in records:
        if str(r.get('channel_chat_id')) != str(chat) or r.get('status') != 'active':
            continue
        ids, episodes = r.get('channel_message_ids'), r.get('episodes')
        if r.get('channel_messages_parse_ok') is not True or not isinstance(ids, list):
            continue
        if any(not isinstance(x, int) or isinstance(x, bool) or x <= 0 for x in ids):
            continue
        valid_episodes = (r.get('episodes_parse_ok') is True and isinstance(episodes, list)
                          and all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in episodes)
                          and len(ids) == len(episodes))
        for i, mid in enumerate(ids):
            m = {'name': r.get('anime_name') or '', 'season': r.get('season_num') or '',
                 'quality': r.get('quality') or '', 'type': r.get('anime_type') or '',
                 'episode': str(episodes[i]) if valid_episodes else ''}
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
    # The source API has no authoritative season-wide total.
    return '\n'.join((f"⛩ Anime Name: {field('name')}", f"🏵 Season: {season}",
        '✨ Season Episode Count: -', f"🕯 File Episode: {field('episode')}",
        f"🎥 Quality: {field('quality')}", f"🏷 Type: {anime_type or '-'}", f'🆔 Message ID: {mid}'))
