import React, { useEffect, useMemo, useRef, useState } from "react";
import {GiftValue} from './Valuation.jsx';

const fmt = (value) =>
  value == null ? "—" : Number(value).toLocaleString("zh-CN");
const timestamp = (value, full = false) =>
  value
    ? new Date(value * 1000).toLocaleString("zh-CN", {
        timeZone: "Asia/Shanghai",
        hour12: false,
        ...(full ? { month: "2-digit", day: "2-digit" } : {}),
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      })
    : "—";

export function DiamondValue(props) {
  return <GiftValue {...props}/>;
}

export function GiftOverview({ summary,scope='anchor' }) {
  if (!summary) return null;
  return (
    <>
      <div className="gift-overview">
        <div>
          <span>已监测礼物总数</span>
          <strong>
            {fmt(summary.quantity)}
            <small> 个</small>
          </strong>
        </div>
        <div>
          <span>去重送礼人数</span>
          <strong>
            {fmt(summary.senders)}
            <small> 人</small>
          </strong>
        </div>
        <div>
          <span>已知总价值</span>
          <GiftValue value={summary.known_diamonds} quantity={summary.quantity} unpriced={summary.unpriced_quantity} estimates="income" scope={scope} needsReview={summary.counts_need_review} prominent/>
        </div>
      </div>
      <p className="valuation-note">
        共 {fmt(summary.gift_types)} 种礼物，按送出时消息中的单价统计。
        {summary.review_reasons?.length>0&&<>存在待核消息，异常消息已隔离，保留的待核原记录值不代表已核实数量与收入；暂停相关收入估算。</>}
        {summary.unpriced_quantity > 0 && (
          <>
            另有 <b>{fmt(summary.unpriced_quantity)}</b>{" "}
            个礼物未取得价格，未计入已知总价值。
          </>
        )}
        {summary.unknown_sender_quantity > 0 && (
          <>部分消息缺少用户标识，送礼人数可能不完整。</>
        )}
      </p>
    </>
  );
}

export function GiftSummary({ gifts = [] }) {
  const [sort, setSort] = useState({
    key: "known_diamonds",
    direction: "desc",
  });
  const sorted = useMemo(() => {
    const value = (row) =>
      sort.key === "price"
        ? row.max_unit_diamonds
        : sort.key === "known_diamonds" && row.min_unit_diamonds == null
          ? null
          : row[sort.key];
    return [...gifts].sort((a, b) => {
      const left = value(a),
        right = value(b);
      if (left == null)
        return right == null
          ? a.gift_name.localeCompare(b.gift_name, "zh-CN")
          : 1;
      if (right == null) return -1;
      const delta =
        sort.key === "gift_name"
          ? left.localeCompare(right, "zh-CN")
          : left - right;
      return (
        (sort.direction === "asc" ? delta : -delta) ||
        a.gift_name.localeCompare(b.gift_name, "zh-CN")
      );
    });
  }, [gifts, sort]);
  const columns = [
    ["gift_name", "礼物"],
    ["quantity", "已监测数量"],
    ["senders", "送礼人数"],
    ["price", "单价"],
    ["known_diamonds", "合计价值"],
  ];
  return (
    <div className="gift-summary-scroll">
      <table className="gift-detail-table sortable-gifts" aria-label="按礼物分类统计">
        <thead>
          <tr>
            {columns.map(([key, label]) => (
              <th
                key={key}
                scope="col"
                aria-sort={
                  sort.key === key
                    ? sort.direction === "asc"
                      ? "ascending"
                      : "descending"
                    : "none"
                }
              >
                <button
                  onClick={() =>
                    setSort((previous) => ({
                      key,
                      direction:
                        previous.key === key && previous.direction === "desc"
                          ? "asc"
                          : "desc",
                    }))
                  }
                  aria-label={`按${label}排序`}
                >
                  {label}
                  <i
                    className={`bi bi-${sort.key === key ? (sort.direction === "asc" ? "sort-up" : "sort-down") : "arrow-down-up"}`}
                    aria-hidden="true"
                  />
                </button>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {sorted.map((gift) => (
            <tr key={`${gift.gift_id}-${gift.gift_name}`}>
              <td>
                <div className="gift-detail-name">
                  {gift.icon && <img src={gift.icon} alt="" loading="lazy" />}
                  <span>{gift.gift_name}</span>
                </div>
              </td>
              <td data-label="已监测数量">{fmt(gift.quantity)}</td>
              <td data-label="送礼人数">
                {fmt(gift.senders)} 人
                {gift.unknown_sender_quantity > 0 && (
                  <small className="muted">部分用户标识缺失</small>
                )}
              </td>
              <td data-label="单价">
                {gift.min_unit_diamonds == null ? (
                  <span className="muted">未提供</span>
                ) : gift.min_unit_diamonds === gift.max_unit_diamonds ? (
                  <GiftValue value={gift.min_unit_diamonds} dense/>
                ) : (
                  `${fmt(gift.min_unit_diamonds)}–${fmt(gift.max_unit_diamonds)} 钻`
                )}
              </td>
              <td data-label="合计价值">
                <DiamondValue
                  needsReview={gift.counts_need_review}
                  value={
                    gift.min_unit_diamonds == null ? null : gift.known_diamonds
                  }
                  unpriced={gift.unpriced_quantity}
                  quantity={gift.quantity}
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {!gifts.length && <p className="no-gifts">尚未监测到可统计的礼物</p>}
    </div>
  );
}

export const GiftEventTable=React.memo(function GiftEventTable({
  records = [],
  fullDate = false,
  loading = false,
}) {
  return (
    <div className="gift-records-scroll">
      <table className="gift-records-table" aria-label="送礼记录">
        <colgroup>{['time','user','level','gift','recipient','quantity','unit','total'].map(c=><col className={'event-'+c} key={c}/>)}</colgroup>
        <thead>
          <tr>
            <th>首次记录时间</th>
            <th>送礼用户</th>
            <th>财富等级</th>
            <th>礼物</th>
            <th>收礼对象</th>
            <th>个数</th>
            <th>单价</th>
            <th>合计价值</th>
          </tr>
        </thead>
        <tbody>
          {records.map((row) => (
            <tr key={row.event_key}>
              <td className="record-time" data-label="首次记录时间">
                <time
                  title={`首次记录 ${timestamp(row.observed_at, true)} · 最近更新 ${timestamp(row.updated_at, true)} · 场次 ${row.room_id}`}
                >
                  {timestamp(row.observed_at, fullDate)}
                </time>
              </td>
              <td data-label="送礼用户">
                <span
                  className={`record-user ${row.sender_name ? "" : "muted"}`}
                  title={row.sender_name || "旧版未保存或消息未提供昵称"}
                >
                  {row.sender_name || "未记录昵称"}
                </span>
              </td>
              <td data-label="财富等级">
                {row.sender_level == null ? (
                  <span className="muted">—</span>
                ) : (
                  <span className="wealth-level">
                    Lv.{fmt(row.sender_level)}
                  </span>
                )}
              </td>
              <td data-label="礼物">
                <span className="record-gift" title={row.gift_name}>
                  {row.gift_name}
                </span>
              </td>
              <td data-label="收礼对象" className="record-recipient" title={row.recipient_name || '旧记录未保存或消息未提供收礼对象'}>{row.recipient_name || '未记录'}</td>
              <td data-label="个数" className="numeric">{fmt(row.quantity)}</td>
              <td data-label="单价" className="numeric">
                {row.unit_diamonds == null
                  ? "—"
                  : <GiftValue value={row.unit_diamonds} dense/>}
              </td>
              <td data-label="合计价值" className="numeric">
                <DiamondValue needsReview={row.counts_need_review||row.accounting_version!==2} value={row.total_diamonds} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {!records.length && (
        <p className="no-gifts">
          {loading ? "正在读取送礼记录…" : "当前范围暂无送礼记录"}
        </p>
      )}
    </div>
  );
});

export function DonorRanking({ donors = [], expanded=false }) {
  if (!donors.length) return null;
  const rows = (
      <div className="donor-rows">
        {donors.map((donor, index) => (
          <div key={donor.sender_key}>
            <span className={`rank rank-${index + 1}`}>{index + 1}</span>
            <span
              className="donor-name"
              title={donor.sender_name || "未记录昵称"}
            >
              {donor.sender_name || "未记录昵称"}
              {donor.sender_level != null && (
                <small className="wealth-level">
                  Lv.{fmt(donor.sender_level)}
                </small>
              )}
            </span>
            <span className="muted">{fmt(donor.quantity)} 个</span>
            <DiamondValue
              needsReview={donor.counts_need_review}
              value={donor.known_diamonds}
              unpriced={donor.unpriced_quantity}
              quantity={donor.quantity}
            />
          </div>
        ))}
      </div>
  );
  if (expanded) return rows;
  return (
    <details className="donor-ranking">
      <summary>送礼贡献 TOP 5<span>按已知价值排序</span></summary>
      {rows}
    </details>
  );
}

const giftSearchLabels = {
  exact: '礼物全名',
  gift: '礼物名包含',
  sender: '送礼人昵称',
  either: '礼物或昵称',
};

export function LazyDonorRanking({streamer,roomId,search='',searchMode='exact',day='',asOf,onToggle,liveData,giftTotals,waiting=false}){
 const key=JSON.stringify([streamer.id,streamer.gift_scope,roomId,search,searchMode,day,asOf]);
 const [open,setOpen]=useState(false),[data,setData]=useState(null),[error,setError]=useState('');
 useEffect(()=>{
  if(!open||onToggle||waiting)return;let gone=false,pending=false;const ctrl=new AbortController();
  async function load(){if(document.hidden||pending)return;document.removeEventListener('visibilitychange',load);pending=true;try{const query=new URLSearchParams({senders:'true'});if(roomId)query.set('room_id',roomId);if(search){query.set('search',search);query.set('search_mode',searchMode);}if(day)query.set('day',day);if(asOf)query.set('as_of',asOf);
   const r=await fetch(`/api/streamers/${streamer.id}/senders?${query}`,{signal:ctrl.signal});if(!r.ok)throw Error('送礼排行暂时无法读取');const d=await r.json();if(!gone){setData({key,rows:d.top_senders});setError('');}
  }catch(e){if(!gone&&e.name!=='AbortError')setError(e.message);}finally{pending=false;}}
  setData(null);setError('');document.addEventListener('visibilitychange',load);load();return()=>{gone=true;ctrl.abort();document.removeEventListener('visibilitychange',load);};
 },[open,streamer.id,streamer.gift_scope,roomId,search,searchMode,day,asOf,onToggle,waiting,key]);
 const ranking=onToggle?liveData:!waiting&&data?.key===key?data.rows:null;
 const total=giftTotals?.known_diamonds;
 const top=ranking?.reduce((sum,row)=>sum+row.known_diamonds,0);
 const share=total>0&&top!=null&&top<=total&&!giftTotals?.counts_need_review?(100*top/total).toFixed(1):null;
 return <details className="lazy-donors" onToggle={e=>{setOpen(e.currentTarget.open);onToggle?.(e.currentTarget.open);}}><summary>送礼贡献 TOP 5 · {open?'按已知价值排序':'展开加载'}</summary>{open&&(error?<p role="alert">{error}</p>:ranking==null?<p>正在读取…</p>:ranking.length?<>{share!=null&&<p className="gift-concentration" title="分子为本榜已识别送礼人的已知钻石，分母为同一天同一范围的全部已知钻石。未定价部分不参与。">前 {ranking.length} 位已识别用户合计 <strong>{fmt(top)}</strong> 钻，占今日已知钻石 <strong>{share}%</strong></p>}<DonorRanking donors={ranking} expanded/></>:<p>暂无可统计的送礼用户</p>)}</details>;
}

export function GiftHistory({ streamer, Modal, onClose }) {
  const [response, setResponse] = useState(null);
  const [mode, setMode] = useState("exact");
  const [draft, setDraft] = useState("");
  const [composing, setComposing] = useState(false);
  const [search, setSearch] = useState("");
  const [day, setDay] = useState("");
  const [order, setOrder] = useState("desc");
  const [page, setPage] = useState(1);
  const boundary = useRef(null);
  const [snapshot, setSnapshot] = useState(() => Date.now() / 1000);
  const days = useMemo(
    () =>
      Array.from({ length: 7 }, (_, index) =>
        new Date(snapshot * 1000 + 8 * 3600000 - index * 86400000)
          .toISOString()
          .slice(0, 10),
      ),
    [snapshot],
  );
  const term = draft.trim();
  const waiting = composing || term !== search;
  const key = JSON.stringify([streamer.id,streamer.gift_scope,page,mode,search,day,order,snapshot]);
  const current = !waiting && response?.key === key ? response : null;
  const loading = !current;
  const result = current?.data;
  const error = current?.error;
  useEffect(() => {
    if (composing || term === search) return;
    const timer = setTimeout(() => {setPage(1);setSearch(term);}, 350);
    return () => clearTimeout(timer);
  }, [term, search, composing]);
  useEffect(() => {
    if (waiting) return;
    const controller = new AbortController();
    setResponse(null);
    const query = new URLSearchParams({
      page: String(page),
      page_size: "50",
      ...(boundary.current?.id === streamer.id ? {as_of: boundary.current.cursor} : {}),
      senders:'false',
      search,
      search_mode: mode,
      order,
    });
    if (day) query.set("day", day);
    fetch(`/api/streamers/${streamer.id}/gifts?${query}`, {
      signal: controller.signal,
    })
      .then(async (response) => {
        if (!response.ok) throw new Error("历史记录暂时无法读取，请刷新重试");
        const data = await response.json();
        if (!controller.signal.aborted) {
          boundary.current = {id: streamer.id, cursor: data.snapshot ?? data.as_of};
          setResponse({key,data});
        }
      })
      .catch((reason) => {
        if (!controller.signal.aborted) setResponse({key,error:reason.message});
      });
    return () => controller.abort();
  }, [streamer.id, page, search, mode, day, order, snapshot, waiting, key]);
  const refresh = () => {
    setPage(1);
    boundary.current = null;
    setSnapshot(prev => Math.max(Date.now() / 1000, prev + 0.001));
  };
  return (
    <Modal
      title={`${streamer.nickname} · 送礼历史`}
      onClose={onClose}
      className="history-modal"
    >
      <p className="history-intro">
        最近 7 个自然日 · 按首次记录日期筛选 · 同轮连击为整组累计数量。跨零点连击归入首次记录日；日报按各日新增量统计，两者口径不同。
      </p>
      <form
        className="history-filters"
        onSubmit={(event) => {
          event.preventDefault();
          if (composing) return;
          setSearch(term);
          setPage(1);
          if (term === search && page === 1) refresh();
        }}
      >
        <select aria-label="搜索范围" value={mode} onChange={event=>{
          setMode(event.target.value);setSearch(term);setPage(1);
        }}>
          {Object.entries(giftSearchLabels).map(([value,label])=>
            <option key={value} value={value}>{label}</option>)}
        </select>
        <label className="history-search">
          <span className="sr-only">搜索送礼用户或礼物</span>
          <i className="bi bi-search" aria-hidden="true" />
          <input
            type="search"
            value={draft}
            maxLength={100}
            onChange={(event) => setDraft(event.target.value)}
            onCompositionStart={()=>setComposing(true)}
            onCompositionEnd={event=>{setDraft(event.currentTarget.value);setComposing(false);}}
            placeholder={mode==="exact"?"输入完整礼物名，如人气票":mode==="sender"?"输入送礼人昵称":mode==="gift"?"输入部分礼物名":"输入礼物名或昵称"}
          />
        </label>
        <button className="secondary" type="submit">
          搜索
        </button>
        {(draft||search)&&<button type="button" className="text-button" onClick={()=>{
          setDraft("");setSearch("");setPage(1);
        }}>清空搜索</button>}
        <select
          value={day}
          aria-label="首次记录日期"
          onChange={(event) => {
            setDay(event.target.value);
            setPage(1);
          }}
        >
          <option value="">全部 7 天</option>
          {days.map((value) => (
            <option key={value} value={value}>
              {value}
            </option>
          ))}
        </select>
        <select
          value={order}
          aria-label="历史时间排序"
          onChange={(event) => {
            setOrder(event.target.value);
            setPage(1);
          }}
        >
          <option value="desc">最新在前</option>
          <option value="asc">最早在前</option>
        </select>
        <button
          className="secondary refresh-history"
          type="button"
          onClick={refresh}
        >
          <i className="bi bi-arrow-clockwise" aria-hidden="true" /> 刷新记录
        </button>
      </form>
      {error && (
        <div className="notice error" role="alert">
          {error}
        </div>
      )}
      <GiftOverview summary={result?.summary} scope={streamer.gift_scope} />
      <div className="history-results-info">
        <span>
          {loading ? "正在读取…" : error ? "本次查询未完成" : `共 ${fmt(result?.total || 0)} 条记录`}
          {term && ` · ${giftSearchLabels[mode]}「${term}」`}
          {mode==="exact"&&term&&!loading&&!error&&!result?.total&&<button type="button" className="text-button" onClick={()=>{setMode("gift");setPage(1);}}>按部分礼物名查找</button>}
        </span>
        <span>新增记录截至 {timestamp(snapshot, true)}</span>
      </div>
      {!error&&<GiftEventTable
        records={result?.items || []}
        fullDate
        loading={loading}
      />}
      <div className="history-pagination">
        <span>每页 50 条</span>
        <div>
          <button
            className="secondary"
            disabled={loading || page <= 1}
            onClick={() => setPage((value) => value - 1)}
          >
            上一页
          </button>
          <span>
            第 {fmt(page)} / {fmt(result?.pages || page)} 页
          </span>
          <button
            className="secondary"
            disabled={loading || !result || page >= result.pages}
            onClick={() => setPage((value) => value + 1)}
          >
            下一页
          </button>
        </div>
      </div>
      <LazyDonorRanking streamer={streamer} search={search} searchMode={mode} waiting={loading||!!error} day={day} asOf={result?.snapshot ?? result?.as_of}/>
      <p className="valuation-note">
        价格、昵称或财富等级未取得时显示“—”或“未记录”；旧版没有保存的资料无法追溯补齐。价值单位为钻，不代表主播实际到账收益。
      </p>
    </Modal>
  );
}
