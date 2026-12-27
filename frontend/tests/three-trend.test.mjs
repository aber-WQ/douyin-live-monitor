import test from 'node:test';
import assert from 'node:assert/strict';
import {trendQueries} from '../src/monitoring.mjs';

test('default three charts share one current-hour query plus one online-window query',()=>{
 const queries=trendQueries({popularity:'current_hour',supporters:'current_hour',online:'15m'});
 assert.equal(queries.length,2);
 assert.deepEqual(queries[0].metrics,['popularity','supporters']);
 assert.deepEqual(queries[1].metrics,['online']);
 assert.equal(queries[0].key,'current_hour:1');
});

test('independent ranges only require distinct histories and preserve every metric',()=>{
 const shared=trendQueries({popularity:'current_hour',supporters:'current_hour',online:'current_hour'});
 assert.equal(shared.length,1);
 assert.deepEqual(shared[0].metrics,['popularity','supporters','online']);
 const split=trendQueries({popularity:'6',supporters:'current_hour',online:'15m'});
 assert.equal(split.length,3);
 assert.deepEqual(split.flatMap(q=>q.metrics),['popularity','supporters','online']);
});
