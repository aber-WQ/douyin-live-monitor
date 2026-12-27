export const METRICS = {
  popularity: { label: "本小时人气值", delta: "popularity_delta", unit: "" },
  supporters: {
    label: "本小时助力人数",
    delta: "supporters_delta",
    unit: "人",
  },
  online: { label: "实时在线人数", delta: "online_delta", unit: "人" },
};
// Share the formatters across all cells and hover labels in one browser tab.
const decimals = new Intl.NumberFormat("zh-CN");
export const number = (value) => value == null ? "—" : decimals.format(Number(value));
// An integer tick must remain distinct from its neighbours, even when zoomed.
const tenThousands = new Intl.NumberFormat("zh-CN", {useGrouping:false, maximumFractionDigits:4});
export const rankAxisNumber = value => Math.abs(value) >= 10000 ? tenThousands.format(value / 10000) + "万" : number(value);
export const countAxisNumber = value => Math.abs(value) < 100000 ? number(value) : rankAxisNumber(value);
export const compact = (value) =>
  value == null
    ? "—"
    : value >= 100000000
      ? `${(value / 100000000).toFixed(1)} 亿`
      : value >= 10000
        ? `${(value / 10000).toFixed(1)} 万`
        : number(value);
const localTime = {
  timeZone: "Asia/Shanghai",
  hour12: false,
  hour: "2-digit", minute: "2-digit", second: "2-digit",
};
const timeFormat = new Intl.DateTimeFormat("zh-CN", localTime);
const timestampFormat = new Intl.DateTimeFormat("zh-CN", {
  ...localTime, year: "numeric", month: "numeric", day: "numeric",
});
function timestamp(value, formatter) {
  const ms = Number(value) * 1000;
  return value && Number.isFinite(ms) && Math.abs(ms) <= 8.64e15 ? formatter.format(ms) : "—";
}
export const clock = (value) => timestamp(value, timeFormat);
export const dateTime = (value) => timestamp(value, timestampFormat);
const trendDate = new Intl.DateTimeFormat("zh-CN", {
  timeZone:"Asia/Shanghai", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hour12:false,
});
export function trendTick(ms, spanSeconds) {
  if (spanSeconds >= 86400) return trendDate.format(ms);
  const text = clock(ms / 1000);
  return spanSeconds < 900 ? text : text.slice(0, 5);
}
export const escapeHTML = (value) =>
  String(value).replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );

