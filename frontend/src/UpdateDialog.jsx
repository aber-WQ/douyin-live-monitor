import React, { useEffect, useRef, useState } from "react";

const ACTIVE = new Set(["scheduled", "checking", "stopping", "backing_up", "validating", "installing", "starting", "recovering"]);
const FAILED = new Set(["rolled_back", "recovery_required", "failed_before_update"]);
const PENDING = "douyin-monitor-update";

async function jsonResponse(response) {
  const body = await response.json();
  if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "更新请求未完成，请重试");
  return body;
}

export function UpdateDialog({ Modal, onClose, appToken }) {
  const [status, setStatus] = useState(null);
  const [error, setError] = useState("");
  const [file, setFile] = useState(null);
  const [digest,setDigest]=useState('');
  const validDigest=/^[0-9a-f]{64}$/i.test(digest.trim());
  const [prepared, setPrepared] = useState(null);
  const [uploading, setUploading] = useState(false);
  const [job, setJob] = useState(() => {
    try { return localStorage.getItem(PENDING) || ""; } catch { return ""; }
  });
  const [offline, setOffline] = useState(false);
  const input = useRef(null);
  const result = status?.last_update;
  const watching = Boolean(job) && !(result?.job_id === job && (FAILED.has(result.phase) || result.phase === "completed"));
  const busy = uploading || watching || ACTIVE.has(result?.phase);

  useEffect(() => {
    let cancelled = false;
    let timer;
    async function poll() {
      try {
        const response = await fetch("/api/update/status", { cache: "no-store", signal: AbortSignal.timeout(5000) });
        if (response.status === 404) throw new Error("当前后台还没有更新功能，请先使用新便携包中的“升级旧版.exe”。");
        const value = await jsonResponse(response);
        if (cancelled) return;
        setStatus(value);
        setOffline(false);
        const latest = value.last_update;
        if (job && latest?.job_id === job && (latest.phase === "completed" || FAILED.has(latest.phase))) {
          try { localStorage.removeItem(PENDING); } catch { /* Optional resume hint. */ }
          if (latest.phase === "completed") {
            // Reload also obtains the new process's API token and hashed assets.
            location.reload();
            return;
          }
        }
      } catch (failure) {
        if (cancelled) return;
        if (job) setOffline(true);
        else setError(failure.message);
      }
      if (!cancelled) timer = setTimeout(poll, job ? 1500 : 5000);
    }
    poll();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [job]);

  async function selectFile(event) {
    const selected = event.target.files?.[0];
    if (!selected||!validDigest) return;
    setFile(selected);
    setPrepared(null);
    setError("");
    if (!selected.name.toLowerCase().endsWith(".zip") || selected.size > 1024 ** 3) {
      setError("请选择不超过 1 GB 的完整 Windows 64 位便携 ZIP。");
      return;
    }
    setUploading(true);
    try {
      const value = await jsonResponse(await fetch("/api/update/package", {
        method: "POST", headers: { "Content-Type": "application/zip", "X-App-Token": appToken,
          "X-Release-SHA256":digest.trim() }, body: selected,
      }));
      setPrepared(value);
    } catch (failure) { setError(failure.message); }
    finally { setUploading(false); }
  }

  async function start() {
    if (!prepared) return;
    setError("");
    setJob(prepared.job_id);
    try { localStorage.setItem(PENDING, prepared.job_id); } catch { /* The current modal still tracks it. */ }
    try {
      await jsonResponse(await fetch("/api/update/start", {
        method: "POST", headers: { "Content-Type": "application/json", "X-App-Token": appToken },
        body: JSON.stringify({ job_id: prepared.job_id }),
      }));
    } catch (failure) {
      // A normal shutdown can race the response. The status poll decides whether
      // the helper started; an explicit HTTP error can be shown immediately.
      if (!(failure instanceof TypeError)) {
        setError(failure.message);
        setJob("");
        try { localStorage.removeItem(PENDING); } catch { /* Optional resume hint. */ }
      }
    }
  }

  return (
    <Modal title="软件更新" className="update-modal" onClose={() => !busy && onClose()}>
      <div className="update-heading">
        <span className="update-symbol"><i className="bi bi-arrow-repeat" aria-hidden="true" /></span>
        <div><h3>更新程序，接着记录</h3><p>选择新版便携包，自动备份、更新并重新启动。</p></div>
        <span className="update-version">{status ? `v${status.current_version}` : "读取版本中"}</span>
      </div>
      <div className="update-data">
        <i className="bi bi-database-check" aria-hidden="true" />
        <div><strong>保留这台电脑已有的统计和主播配置</strong><p>更新沿用原数据目录；七个自然日的自动清理规则继续生效。</p><code>{status?.data_directory || "正在读取数据目录…"}</code></div>
      </div>
      {status?.supported === false ? (
        <p className="update-note">请使用便携版更新。旧版可核对发布 SHA256 后退出软件，并复制完整 data 到新版目录。</p>
      ) : (
        <>
          <label className="update-pin">
            <span>可信发布 SHA256</span>
            <input value={digest} spellCheck={false} autoComplete="off" maxLength={72} disabled={busy}
              placeholder="粘贴发布者提供的 64 位校验值" onChange={event=>{setDigest(event.target.value);setPrepared(null);setFile(null);setError('');}}/>
          </label>
          <p className="update-note">从可信发布消息独立取得 SHA256，再选择便携 ZIP。</p>
          <input ref={input} className="update-file-input" type="file" accept=".zip,application/zip" onChange={selectFile} disabled={busy || !status?.supported || !validDigest} aria-label="选择新版便携 ZIP" />
          <button className="update-file" onClick={() => { input.current.value = ""; input.current.click(); }} disabled={busy || !status?.supported || !validDigest}>
            <i className={`bi bi-${uploading ? "hourglass-split" : "file-earmark-zip"}`} aria-hidden="true" />
            <span><strong>{uploading ? "正在校验更新包…" : file?.name || "选择新版便携 ZIP"}</strong><small>{prepared ? `已核对 ${prepared.files.toLocaleString("zh-CN")} 个文件 · ${prepared.same_version ? "可修复安装当前版本" : `将更新至 v${prepared.version}`}` : "使用本项目发布的完整 Windows 64 位便携包，无需解压"}</small></span>
            <i className="bi bi-folder2-open" aria-hidden="true" />
          </button>
          <ol className="update-steps"><li><b>1</b>正常退出并备份</li><li><b>2</b>验证旧数据兼容性</li><li><b>3</b>更新后自动恢复</li></ol>
          <p className="update-note">更新期间会暂停采集，该时段的礼物无法补回。失败时会尝试恢复旧版。请保持电脑开机，预留足够磁盘空间。</p>
        </>
      )}
      {(watching || ACTIVE.has(result?.phase)) && <div className="update-progress" role="status"><i className="bi bi-arrow-repeat" aria-hidden="true" /><div><strong>{offline ? "后台正在重启，等待重新连接…" : result?.job_id === job ? result.message : "正在启动升级助手…"}</strong><p>此页面会自动重连。若长时间未恢复，可重新双击主程序查看结果。</p></div></div>}
      {result && !ACTIVE.has(result.phase) && <div className={`update-result ${FAILED.has(result.phase) ? "failed" : ""}`} role="status"><strong>{result.message}</strong>{result.file && <p>失败文件：<code>{result.file}</code>{result.winerror != null && ` · Windows 错误 ${result.winerror}`}</p>}{result.cleanup_pending && <p>临时更新文件仍被占用，释放后会在下次更新或维护时清理。</p>}{result.backup && <p>升级前备份：<code>{result.backup}</code></p>}</div>}
      {error && <p className="form-error" role="alert">{error}</p>}
      <div className="modal-actions"><button className="secondary" onClick={onClose} disabled={busy}>关闭</button><button className="primary" onClick={start} disabled={!prepared || busy || status?.supported !== true || result?.phase === "recovery_required"}>{busy ? "正在处理…" : prepared ? `备份并${prepared.same_version ? "修复" : "更新"}` : "备份并更新"}</button></div>
    </Modal>
  );
}
