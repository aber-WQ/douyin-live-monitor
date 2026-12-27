import test from "node:test";
import assert from "node:assert/strict";
import {
  DEFAULT_VALUATION,
  estimateDiamonds,
  pricedDiamonds,
  validValuation,
  yuanText,
  centsDecimal,
} from "../src/valuation.mjs";

test("face value and 50 percent preset are estimates; unset tax never means zero tax", () => {
  const result = estimateDiamonds(151231546);
  assert.equal(yuanText(result.face), "¥15,123,154.60");
  assert.equal(yuanText(result.beforeTax), "¥7,561,577.30");
  assert.equal(result.afterTax, null);
  assert.equal(
    estimateDiamonds(151231546, {
      ...DEFAULT_VALUATION,
      effective_tax_percent: "20",
    }).afterTax,
    604926184n,
  );
  assert.equal(
    estimateDiamonds(151231546, {
      ...DEFAULT_VALUATION,
      effective_tax_percent: "0",
    }).afterTax,
    result.beforeTax,
  );
});
test("conversion uses integer ratios and rounds each aggregate once, not rounded intermediary cents", () => {
  const result = estimateDiamonds(1, {
    diamonds_per_yuan: "200",
    platform_fee_percent: "50",
    effective_tax_percent: "10",
  });
  assert.equal(result.face, 1n);
  assert.equal(result.beforeTax, 0n);
  assert.equal(result.afterTax, 0n);
  assert.equal(centsDecimal(estimateDiamonds(3).face), "0.30");
  assert.equal(yuanText(estimateDiamonds(1000000000).face, true), "¥1.0 亿");
});
test("unknown prices remain unknown and explicit free gifts remain zero", () => {
  assert.equal(pricedDiamonds(0, 5, 5), null);
  assert.equal(pricedDiamonds(0, 5, 0), 0);
  assert.equal(estimateDiamonds(null).face, null);
  assert.equal(estimateDiamonds(0).face, 0n);
  assert.equal(estimateDiamonds(Number.MAX_SAFE_INTEGER + 1).face, null);
  for (const value of ["NaN", "-1", "Infinity", "1e2", "0", "1.12345"])
    assert.equal(
      validValuation({ ...DEFAULT_VALUATION, diamonds_per_yuan: value }),
      false,
    );
  assert.equal(
    validValuation({ ...DEFAULT_VALUATION, platform_fee_percent: "101" }),
    false,
  );
});
