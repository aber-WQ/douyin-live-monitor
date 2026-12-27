"""One bounded, source-aware state for hourly counters; never a historical max.

Response clocks establish ordering within a source, not an invented value
generation time. Short dips are held until a later independent response
confirms the decrease persisted.
"""
from collections import Counter
from math import isfinite

PRIORITY={'full':3,'global':2,'room':1}
DECREASE_CONFIRM_SECONDS = 8
MAX_DECREASE_SAMPLE_GAP = 25
FRESH_SECONDS = 90
METRICS = ('popularity','supporters')


class HourlyMetrics:
    def __init__(self):
        self.hour=None;self.values={};self.counts=Counter()
        self.pending_decreases={}

    def observe(self,anchor,room,hour,metric,value,source,observation):
        if type(hour) is not int or not anchor or not room or source not in PRIORITY:return None
        if self.hour is not None and hour<self.hour:
            self.counts['old_hour_rejected']+=1;return None
        key=(str(anchor),str(room),hour,metric);old=self.values.get(key)
        base_metric = metric.removesuffix('_approx')
        approximate = base_metric != metric
        allow_expired_source = base_metric in METRICS
        valid = bool(value) and isinstance(value, str) if approximate else type(value) is int and value >= 0
        if not valid:
            self.counts['missing_held']+=1;return old
        received=observation.get('received_at');requested=observation.get('requested_at',received)
        if any(type(t) not in (int,float) or not isfinite(t) for t in [received,requested]):
            self.counts['missing_time_rejected']+=1;return old
        if observation.get('stat_hour') not in (None,hour):
            self.counts['source_hour_rejected']+=1;return old
        response_at=observation.get('response_at')
        if response_at is not None and (type(response_at) not in (int,float) or not isfinite(response_at)):
            self.counts['missing_time_rejected']+=1;return old
        # Bad/missing candidates must not evict a still valid previous hour.
        if self.hour is None or hour>self.hour:
            self.hour=hour
            self.values.clear()
            self.pending_decreases.clear()
        pending=self.pending_decreases.get(key)
        if pending and not self.is_newer(pending,source,requested,received,response_at,allow_expired_source=allow_expired_source):return old
        if old:
            if not self.is_newer(old,source,requested,received,response_at,allow_expired_source=allow_expired_source):return old
        other = self.values.get((*key[:3], base_metric if approximate else f'{base_metric}_approx'))
        if other and PRIORITY[source] >= PRIORITY[other['source']] and not self.is_newer(other,source,requested,received,response_at):
            return old
        provider=observation.get('session_kind')
        returning_to_exact = bool(old and other and other['at'] > old['at'] and PRIORITY[other['source']] >= PRIORITY[old['source']])
        delta=(value-old['value'] if old and not approximate and not returning_to_exact
               and source==old['source'] and provider==old.get('provider') and received-old['at']<=FRESH_SECONDS else None)
        entry={'value':value,'at':received,'requested_at':requested,'response_at':response_at,
               'source':source,'provider':provider,'delta':delta,'hour_start':hour}
        # An expired higher-priority reading is no longer the comparison
        # baseline when the other verified source resumes this metric.
        replaced_expired_source = old and PRIORITY[source] < PRIORITY[old['source']]
        if old and not approximate and not replaced_expired_source and value<old['value']:
            same_run=(pending and pending['source']==source and pending.get('provider')==provider
                      and requested-pending['requested_at']<=MAX_DECREASE_SAMPLE_GAP)
            first=pending['first_requested_at'] if same_run else requested
            # A duplicate response clock cannot provide the confirmation.
            distinct=not pending or response_at is None or pending['response_at'] is None or response_at>pending['response_at']
            if requested-first<DECREASE_CONFIRM_SECONDS or not distinct:
                self.pending_decreases[key]={**entry,'first_requested_at':first}
                self.counts['decreases_held']+=1
                return old
            self.counts['decreases_confirmed']+=1
        elif pending:
            self.counts['decreases_recovered']+=1
        self.pending_decreases.pop(key,None)
        if len(self.values)>=2048 and key not in self.values:
            expired=next(iter(self.values))
            self.values.pop(expired)
            self.pending_decreases.pop(expired,None)
        self.values[key]=entry;self.counts['accepted']+=1
        if approximate:self.counts[f'{metric}_accepted']+=1
        return entry

    def is_newer(self,previous,source,requested,received,response_at,*,allow_expired_source=False):
        if PRIORITY[source]<PRIORITY[previous['source']] and (not allow_expired_source or received-previous['at']<=FRESH_SECONDS):
            self.counts['weaker_source_held']+=1
            return False
        if requested<previous['requested_at'] or received<previous['at']:
            self.counts['older_request_rejected']+=1
            return False
        if source==previous['source']:
            if response_at is not None and previous['response_at'] is not None and response_at<previous['response_at']:
                self.counts['older_response_rejected']+=1
                return False
            if requested==previous['requested_at']:
                self.counts['duplicate_observation']+=1
                return False
        return True

    def snapshot(self):return dict(self.values)

    def statistics(self):return {'entries':len(self.values),'hour_start':self.hour,'pending_decreases':len(self.pending_decreases),'decisions':dict(self.counts)}


def fields(state,anchor,room,hour,now):
    """The same accepted value/time feeds list, board and ten-second samples."""
    key = (str(anchor),str(room),hour)
    result={}
    times=[]
    for metric in METRICS:
        entry=state.get((*key,metric))
        approximation=state.get((*key,f'{metric}_approx'))
        if not entry and not approximation:continue
        timestamp='popularity_value_at' if metric=='popularity' else 'supporters_at'
        if entry:
            fresh=0<=now-entry['at']<=FRESH_SECONDS
            result.update({metric:entry['value'] if fresh else None,f'{metric}_last_value':entry['value'],
                           f'{metric}_stale':not fresh,f'{metric}_source':entry['source'],f'{metric}_provider':entry.get('provider'),
                           timestamp:entry['at'],f'{metric}_delta':entry['delta'] if fresh else None})
            times.append(entry['at'])
        result.update({f'{metric}_approx':None,f'{metric}_approx_at':None})
        if approximation and (not entry or (approximation['at']>entry['at'] and
                (PRIORITY[approximation['source']]>=PRIORITY[entry['source']] or result[f'{metric}_stale']))):
            at=approximation['at']
            result.update({metric:None,f'{metric}_delta':None,f'{metric}_approx':approximation['value'],
                           f'{metric}_approx_at':at,f'{metric}_approx_source':approximation['source'],
                           f'{metric}_approx_provider':approximation.get('provider'),
                           f'{metric}_stale':not 0<=now-at<=FRESH_SECONDS})
            times.append(at)
        result['hour_start']=hour
    if times:result['popularity_at']=max(times)
    return result
