"""Read-time grouping of legacy monitor entries by the platform's anchor ID.

Original gift keys, prices, timestamps and daily allocations remain untouched.
Names and room entrances are not evidence that two people are the same anchor.
"""

import json


def report_targets(groups, identifiers=None):
    """Representative, retained aliases, and current gift scope as a relation."""
    groups = list(groups)
    if identifiers is None:
        pairs = ((row['id'], row) for row in groups)
    else:
        lookup = {alias: row for row in groups for alias in row['history_ids']}
        pairs = ((identifier, lookup[identifier]) for identifier in identifiers if identifier in lookup)
    targets = [(key, alias, int(row['gift_scope'] == 'room'))
               for key, row in pairs for alias in row['history_ids']]
    return ("""targets(id,streamer_id,room_scope) AS MATERIALIZED (
        SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]'),json_extract(value,'$[2]') FROM json_each(?)
        )""", [json.dumps(targets, separators=(',', ':'))])


def identity_filter(connection, identifier):
    row = connection.execute('SELECT anchor_id FROM streamers WHERE id=?', (identifier,)).fetchone()
    if row and row['anchor_id'] and str(row['anchor_id']) != '0':
        identifiers = [r['id'] for r in connection.execute(
            'SELECT id FROM streamers WHERE anchor_id=? ORDER BY id', (row['anchor_id'],))]
    else:
        identifiers = [identifier]
    return 'streamer_id IN (' + ','.join('?' for _ in identifiers) + ')', identifiers


def representative(connection,identifier):
    row=connection.execute('SELECT * FROM streamers WHERE id=?',(identifier,)).fetchone()
    if row and row['anchor_id'] and str(row['anchor_id'])!='0':
        return connection.execute('''SELECT * FROM streamers WHERE anchor_id=?
          ORDER BY removed,sort_order,created_at,id LIMIT 1''',(row['anchor_id'],)).fetchone()
    return row


def report_streamers(connection):
    groups = {}
    for row in connection.execute('SELECT * FROM streamers ORDER BY removed,sort_order,created_at,id'):
        anchor = row['anchor_id']
        key = ('anchor', anchor) if anchor and str(anchor) != '0' else ('entry', row['id'])
        if key not in groups:
            groups[key] = {**dict(row), 'history_ids': []}
        groups[key]['history_ids'].append(row['id'])
    return list(groups.values())
