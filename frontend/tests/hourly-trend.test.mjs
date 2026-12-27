import test from "node:test";
import assert from "node:assert/strict";
import {
  trendView,
  trendRequest,
  trendTooltipRows,
} from "../src/monitoring.mjs";

test("current hour excludes the preceding ten million spike and stale hour metadata, without inventing zero", () => {
  const hour = 3600 * 100;
  const data = {
    from: hour - 3600,
    to: hour + 30,
    series: [
      {
        id: "a",
        nickname: "A",
        points: [
          {
            at: hour - 10,
            hour_start: hour - 3600,
            popularity: 10000000,
            supporters: 80000,
            online: 100,
          },
          {
            at: hour + 1,
            hour_start: hour - 3600,
            popularity: 10000000,
            supporters: 80000,
            online: 101,
          },
          {
            at: hour + 15,
            hour_start: hour,
            popularity: 100,
            supporters: 2,
            online: 102,
          },
        ],
      },
    ],
  };
  const view = trendView(data, "popularity", "current_hour", hour + 30);
  assert.deepEqual(
    view.series[0].points.map((p) => p.popularity),
    [null, 100],
  );
  assert.deepEqual(
    view.series[0].points.map((p) => p.online),
    [101, 102],
  );
  assert.equal(view.from, hour);
  assert.equal(view.to, hour + 3599.999);
  assert.deepEqual(
    trendTooltipRows(view.series, "supporters", hour + 15).map((p) => p.value),
    [2],
  );
  assert.equal(
    trendView(data, "popularity", "6", hour + 30).series[0].points[0]
      .popularity,
    10000000,
  );
});
test("hourly counts retain both hour boundaries when first selected late", () => {
  const hour = 3600 * 100;
  const data = {
    from: hour - 3600,
    to: hour + 300,
    series: [
      {
        id: "a",
        points: [
          { at: hour + 240, hour_start: hour, popularity: 10 },
          { at: hour + 260, hour_start: hour, popularity: 15 },
        ],
      },
    ],
  };
  for (const metric of ["popularity", "supporters"]) {
    const late=trendView(data,metric,"current_hour",hour+2400);
    assert.equal(late.from,hour);
    assert.equal(late.to,hour+3599.999);
    assert.deepEqual(late.series[0].points.map(point=>point.at),[hour+240,hour+260]);
  }
  assert.deepEqual(trendRequest("current_hour"), {
    window: "current_hour",
    hours: 1,
  });
  assert.deepEqual(trendRequest("15m"), { window: "15m", hours: 1 });
  assert.deepEqual(trendRequest("6"), { window: "rolling", hours: 6 });
});
