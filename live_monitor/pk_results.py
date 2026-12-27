"""Adjudicate terminal native evidence, independently of score magnitudes.

pk_result 1/2 are corroborated by retained native Finish packets and final ranks.
Other enum values remain raw/unknown; the unrelated interactive-game API's enum
is not evidence for this protocol. Multi-person ordinals alone are placements.
"""
NATIVE_RESULTS = {1: 'win', 2: 'loss'}


def _consistent(values):
    known = {v for v in values if v is not None}
    return next(iter(known)) if len(known) == 1 else None


def settle(record):
    players = record['players']
    for p in players:
        p['result'] = 'unknown'
    record.update(result='unknown', result_basis=None)
    if record.get('state') != 'finished' or not record.get('finish_observed'):
        return
    teams = {p.get('team_id') for p in players if p.get('team_id')}
    team_mode = bool(teams) or record.get('team_mode') == 1
    if any(p.get('team_conflict') for p in players):
        return
    groups = [[p for p in players if p.get('team_id') == t] for t in sorted(teams)] if team_mode else [[p] for p in players]
    inferred = [None] * len(groups)
    rank_key = 'team_rank' if team_mode else 'rank'
    ranks = [_consistent((p.get('score') or {}).get(rank_key) for p in g) for g in groups]
    # Only native two-sided ranks establish binary outcomes. In individual
    # multi-person modes the original ordinal is displayed without inventing rules.
    if len(groups) == 2:
        if ranks == [1, 2]:
            inferred = ['win', 'loss']
        elif ranks == [2, 1]:
            inferred = ['loss', 'win']
        elif ranks[0] is not None and ranks[0] == ranks[1]:
            value_key = 'team_value' if team_mode else 'value'
            values = [_consistent((p.get('score') or {}).get(value_key) for p in g) for g in groups]
            if values[0] is not None and values[0] == values[1]:
                inferred = ['draw', 'draw']
    outcomes = []
    for group, ranked in zip(groups, inferred):
        explicit = {NATIVE_RESULTS[p['pk_result']] for p in group if p.get('pk_result') in NATIVE_RESULTS}
        conflict = (any(p.get('result_conflict') or p.get('pk_result_conflict') or (p.get('score') or {}).get(rank_key+'_conflict') or p.get('pk_result') not in (None, 0, 1, 2) for p in group) or len(explicit) > 1 or
                    len({(p.get('score') or {}).get(rank_key) for p in group} - {None}) > 1)
        native = next(iter(explicit)) if len(explicit) == 1 else None
        if native and ranked and native != ranked:
            conflict = True
        outcomes.append((None if conflict else native or ranked, 'native_pk_result' if native else 'final_rank'))
    if len(groups) == 2 and all(o[0] for o in outcomes):
        if [o[0] for o in outcomes] not in [['win', 'loss'], ['loss', 'win'], ['draw', 'draw']]:
            outcomes = [(None, None)] * 2
    for group, (outcome, basis) in zip(groups, outcomes):
        for p in group:
            p['result'] = outcome or 'unknown'
            if p['anchor_id'] == record['anchor_id'] and outcome:
                record.update(result=outcome, result_basis=basis)
