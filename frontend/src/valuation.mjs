export const DEFAULT_VALUATION = {
  diamonds_per_yuan: "10",
  platform_fee_percent: "50",
  effective_tax_percent: null,
};

function decimal(value) {
  if (
    typeof value !== "string" ||
    !/^\d{1,7}(?:\.\d{1,4})?$/.test(value.trim())
  )
    return null;
  const [whole, fraction = ""] = value.trim().split(".");
  return { n: BigInt(whole + fraction), d: 10n ** BigInt(fraction.length) };
}
export function validValuation(settings) {
  if (!settings || typeof settings !== "object") return false;
  const rate = decimal(settings.diamonds_per_yuan),
    fee = decimal(settings.platform_fee_percent);
  const tax =
    settings.effective_tax_percent === null
      ? null
      : decimal(settings.effective_tax_percent);
  return Boolean(
    rate &&
      rate.n > 0n &&
      rate.n <= 1000000n * rate.d &&
      fee &&
      fee.n <= 100n * fee.d &&
      (settings.effective_tax_percent === null ||
        (tax && tax.n <= 100n * tax.d)),
  );
}
export function pricedDiamonds(value, quantity, unpriced) {
  return quantity > 0 && quantity === unpriced
    ? null
    : Number.isSafeInteger(value) && value >= 0
      ? value
      : null;
}
export function estimateDiamonds(value, settings = DEFAULT_VALUATION) {
  if (!Number.isSafeInteger(value) || value < 0 || !validValuation(settings))
    return { face: null, beforeTax: null, afterTax: null };
  const rate = decimal(settings.diamonds_per_yuan),
    fee = decimal(settings.platform_fee_percent);
  let n = BigInt(value) * 100n * rate.d,
    d = rate.n;
  const rounded = () => (n * 2n + d) / (d * 2n);
  const face = rounded();
  n *= 100n * fee.d - fee.n;
  d *= 100n * fee.d;
  const beforeTax = rounded();
  if (settings.effective_tax_percent === null)
    return { face, beforeTax, afterTax: null };
  const tax = decimal(settings.effective_tax_percent);
  n *= 100n * tax.d - tax.n;
  d *= 100n * tax.d;
  return { face, beforeTax, afterTax: rounded() };
}
export function centsDecimal(value) {
  return value === null
    ? ""
    : `${value / 100n}.${String(value % 100n).padStart(2, "0")}`;
}
export function yuanText(cents, abbreviated = false) {
  if (cents === null) return "—";
  if (abbreviated && cents >= 1000000n) {
    const unit = cents >= 10000000000n ? 10000000000n : 1000000n;
    const label = unit === 10000000000n ? "亿" : "万";
    const tenths = (cents * 10n + unit / 2n) / unit;
    return `¥${(tenths / 10n).toLocaleString("zh-CN")}.${tenths % 10n} ${label}`;
  }
  return `¥${(cents / 100n).toLocaleString("zh-CN")}.${String(cents % 100n).padStart(2, "0")}`;
}
