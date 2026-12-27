import React, { createContext, useContext, useState } from "react";
import {
  DEFAULT_VALUATION,
  estimateDiamonds,
  pricedDiamonds,
  validValuation,
  yuanText,
} from "./valuation.mjs";
import { number, compact } from "./formatting.mjs";
import "./valuation.css";

const Context = createContext(DEFAULT_VALUATION);
export function ValuationProvider({ value, children }) {
  return (
    <Context.Provider
      value={value && validValuation(value) ? value : DEFAULT_VALUATION}
    >
      {children}
    </Context.Provider>
  );
}
export const useValuation = () => useContext(Context);

export function GiftValue({
  value,
  quantity,
  unpriced = 0,
  estimates = "face",
  dense = false,
  prominent = false,
  scope = "anchor",
  needsReview = false,
}) {
  needsReview = Boolean(needsReview);
  const settings = useValuation();
  const diamonds = needsReview && quantity===0 ? null : pricedDiamonds(value, quantity, unpriced);
  const amounts = estimateDiamonds(diamonds, settings);
  const prefix =
    scope === "room" ? "全厅" : scope === "aggregate" ? "汇总" : "";
  const scopeHint =
    scope === "room" ? "全厅金额包含麦上嘉宾，不代表房主本人到账；" : "";
  return (
    <span
      className={`gift-value ${prominent ? "prominent" : ""}`}
      data-full-diamonds={diamonds ?? ""}
    >
      <strong
        className="diamond-main"
        title={diamonds === null ? "价格未提供" : `${number(diamonds)} 钻`}
      >
        {diamonds === null ? "—" : compact(diamonds)} <span>钻</span>
      </strong>
      {diamonds >= 10000 && (
        <small className="diamond-exact">{number(diamonds)} 钻</small>
      )}
      {needsReview && <small className="valuation-unpriced">数量待核 · 原记录值</small>}
      {diamonds !== null && !needsReview && (
        <small
          className="valuation-money"
          title={`按 ${settings.diamonds_per_yuan} 钻/元估算礼物面值：${yuanText(amounts.face)}`}
        >
          面值 ≈ {yuanText(amounts.face, dense)}
        </small>
      )}
      {estimates === "income" && diamonds !== null && !needsReview && (
        <>
          <small
            className="valuation-money"
            title={`${scopeHint}按平台扣除 ${settings.platform_fee_percent}% 估算税前到账：${yuanText(amounts.beforeTax)}，暂不计公会抽成`}
          >
            {prefix}税前预计 ≈ {yuanText(amounts.beforeTax, dense)}
          </small>
          <small
            className="valuation-net"
            title={
              scopeHint +
              (settings.effective_tax_percent === null
                ? "填写有效税率后按设定比例估算；不是平台结算账单"
                : `按有效税率 ${settings.effective_tax_percent}% 估算：${yuanText(amounts.afterTax)}，暂不计公会抽成`)
            }
          >
            {prefix}税后预计
            {amounts.afterTax === null
              ? "：待设置税率"
              : ` ≈ ${yuanText(amounts.afterTax, dense)}`}
          </small>
        </>
      )}
      {unpriced > 0 && (
        <small className="valuation-unpriced">
          {diamonds !== null ? "已知部分 · " : ""}
          {number(unpriced)} 个未定价
        </small>
      )}
    </span>
  );
}

export function ValuationDialog({ Modal, api, onClose, onSaved }) {
  const current = useValuation();
  const [draft, setDraft] = useState({
    ...current,
    effective_tax_percent: current.effective_tax_percent ?? "",
  });
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const settings = {
    ...draft,
    effective_tax_percent:
      draft.effective_tax_percent.trim() === ""
        ? null
        : draft.effective_tax_percent,
  };
  const valid = validValuation(settings);
  async function save(event) {
    event.preventDefault();
    if (!valid) return;
    setBusy(true);
    setError("");
    try {
      await api("/api/valuation", "PUT", settings);
      onSaved();
      onClose();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      title="礼物金额折算"
      onClose={() => !busy && onClose()}
      className="valuation-modal"
    >
      <form onSubmit={save} className="valuation-form">
        <p className="form-hint">
          按已知钻石价值估算，暂不计公会抽成。默认平台扣除50%是本项目的预设，不代表所有主播的实际结算比例。
        </p>
        {[
          ["diamonds_per_yuan", "每 1 元对应钻石数"],
          ["platform_fee_percent", "平台扣除比例（%）"],
          ["effective_tax_percent", "有效税率（%，留空待设置）"],
        ].map(([key, label]) => (
          <label key={key}>
            {label}
            <input
              aria-label={label}
              inputMode="decimal"
              value={draft[key]}
              disabled={busy}
              onChange={(e) =>
                setDraft((old) => ({ ...old, [key]: e.target.value }))
              }
            />
          </label>
        ))}
        <p className="form-hint">
          税前预计 = 礼物面值 ×（1 − 平台扣除比例）；税后预计再乘（1 −
          有效税率）。有效税率由你填写，未设置不当作0%；实际结算和个税申报以平台、合同及税务资料为准。
        </p>
        <p className="form-hint">
          仅改变展示与导出的估算金额，原钻石记录、排序与统计保留。各汇总独立折算至分，逐行相加可能有分位差。
        </p>
        {valid ? (
          <div className="valuation-preview">
            <span>示例：100,000 钻</span>
            <ValuationProvider value={settings}>
              <GiftValue value={100000} estimates="income" prominent />
            </ValuationProvider>
          </div>
        ) : (
          <p role="alert" className="form-error">
            钻石比例需大于0且不超过1,000,000；扣除比例和税率需在0–100之间，最多4位小数。
          </p>
        )}
        {error && (
          <p role="alert" className="form-error">
            {error}
          </p>
        )}
        <div className="modal-actions">
          <button
            type="button"
            className="secondary"
            disabled={busy}
            onClick={onClose}
          >
            取消
          </button>
          <button className="primary" disabled={busy || !valid}>
            {busy ? "正在保存…" : "保存折算设置"}
          </button>
        </div>
      </form>
    </Modal>
  );
}
