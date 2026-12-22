import { useEffect, useRef, useState } from "preact/hooks";
import { fileToBase64, get, post } from "../api";
import "./syncRelease.css";

type Seed = { logical?: string; draft?: string };
type Defaults = { configured: boolean; message?: string; items: { logical: string; label: string }[]; fromVersion: string; toVersion: string };
type Preview = { logical: string; original: string; width: number; height: number; beforeSha256: string; sha256?: string; bytes?: number };
type Receipt = { name: string; downloadUrl: string; packageBytes: number; packageSha256: string };

export function ReleaseDialog({ logical, draft, disabled }: Seed & { disabled: boolean }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [open, setOpen] = useState(false);
  return <>
    <button disabled={disabled} onClick={() => { setOpen(true); ref.current?.showModal(); }}>打包发布</button>
    <dialog class="sync-modal" ref={ref} aria-label="打包发布" onClose={() => setOpen(false)}>
      {open && <SyncRelease logical={logical} draft={draft} close={() => ref.current?.close()} />}
    </dialog>
  </>;
}

const root = "/api/sync-release/";
export function SyncRelease({ logical: preset, draft, close }: Seed & { close?: () => void }) {
  const [defaults, setDefaults] = useState<Defaults>();
  const [target, setTarget] = useState("");
  const [logical, setLogical] = useState(preset || "");
  const [filter, setFilter] = useState("");
  const [image, setImage] = useState("");
  const [filename, setFilename] = useState("");
  const [original, setOriginal] = useState<Preview>();
  const [preview, setPreview] = useState<Preview>();
  const [receipt, setReceipt] = useState<Receipt>();
  const [busy, setBusy] = useState(false);
  const [reading, setReading] = useState(!!draft);
  const [error, setError] = useState("");
  const [fileError, setFileError] = useState("");
  const [startupError, setStartupError] = useState("");
  const [retry, setRetry] = useState(0);
  const file = useRef<HTMLInputElement>(null);
  const request = { logical, fromVersion: defaults?.fromVersion, toVersion: target };
  const reset = () => { setPreview(undefined); setReceipt(undefined); setError(""); };

  useEffect(() => {
    let live = true;
    get<Defaults>(root + "defaults").then(data => {
      if (!live) return;
      setDefaults(data);
      setTarget(data.toVersion);
      if (!preset) setLogical(data.items[0]?.logical || "");
    }, e => { if (live) setStartupError(e.message); });
    return () => { live = false; };
  }, [preset]);

  async function load(blob: Promise<Blob>, name: string) {
    reset(); setReading(true); setFileError(""); setImage(""); setFilename("");
    try {
      const png = await blob;
      if (!png.size || png.size > 16 * 1024 * 1024) throw new Error("请选择非空且不超过 16 MiB 的 PNG 文件。");
      setImage("data:image/png;base64," + await fileToBase64(png));
      setFilename(name);
    } catch (e) { setFileError((e as Error).message); }
    finally { setReading(false); }
  }
  useEffect(() => {
    if (draft) void load(fetch(draft).then(r => {
      if (!r.ok) throw new Error("无法读取草稿，请重新选择 PNG。");
      return r.blob();
    }), "编辑台上传的原画");
  }, [draft]);

  useEffect(() => {
    if (!defaults?.configured || !logical || reading) return;
    let live = true;
    const timer = setTimeout(() => {
      post<Preview>(root + "preview", image ? { ...request, image } : request, { readonly: true })
        .then(result => { if (live) { setPreview(result); setOriginal(result); } }, e => { if (live) setError(e.message); });
    }, 220);
    return () => { live = false; clearTimeout(timer); };
  }, [logical, defaults, image, target, reading, retry]);

  const problem = startupError || (defaults && !defaults.configured ? defaults.message || "未配置资源基线，请先载入服主提供的资源目录。" :
    defaults && !logical ? "当前基线没有可替换的立绘。" : fileError || error);
  const ready = !!(preview?.sha256 && image && !problem && !reading && !busy && !receipt);
  async function build() {
    if (!ready || !preview) return;
    setBusy(true);
    try {
      const result = await post<Receipt>(root + "build", { ...request, image, beforeSha256: preview.beforeSha256, sha256: preview.sha256 });
      setReceipt(result);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  const items = defaults?.items || [];
  const selected = items.find(i => i.logical === logical);
  const matches = items.filter(i => (i.label + " " + i.logical).toLowerCase().includes(filter.trim().toLowerCase()));
  const status = busy ? "打包中…" : receipt ? "已就绪" : problem ? "需处理" : reading ? "读取中…" :
    !defaults ? "加载中…" : !preview ? "校验中…" : ready ? "校验通过" : "待选新图";
  return <section class="sync-pack">
    <div class="sync-heading">
      <div><h1>打包发布</h1><span class="muted">仅生成本地文件，不会自动上线。请将同步包交给服主审核。</span></div>
      <strong role="status" class={problem ? "bad" : ready || receipt ? "ok" : ""}>{status}</strong>
      {close && <button onClick={close} disabled={busy}>返回编辑</button>}
    </div>
    <div class="sync-grid">
      <section>
        <h2>替换立绘</h2>
        {!preset && items.length > 1 && <>
          <input type="search" placeholder="搜索角色或文件名" aria-label="搜索立绘" value={filter}
            onInput={e => setFilter(e.currentTarget.value)} disabled={busy || reading}/>
          <select size={6} aria-label="选择立绘" value={logical} disabled={busy || reading}
            onChange={e => { reset(); setOriginal(undefined); setLogical(e.currentTarget.value); setImage(""); setFilename(""); setFileError(""); }}>
            {matches.map(i => <option key={i.logical} value={i.logical} title={i.logical}>{i.label}</option>)}
          </select>
          {!matches.length && <small>未找到匹配项，当前选择保持不变。</small>}
        </>}
        <strong>{selected?.label || "当前立绘"}</strong>
        <small>{logical}</small>
        <input hidden type="file" ref={file} accept="image/png" onChange={e => {
          const f = e.currentTarget.files?.[0];
          if (f) void load(Promise.resolve(f), f.name);
          e.currentTarget.value = "";
        }}/>
        <button class="sync-upload" disabled={reading || busy || !logical || !defaults?.configured}
          onClick={() => file.current?.click()}>{image ? "重新选择 PNG" : "选择新立绘 PNG"}</button>
        {filename && <small>{filename}</small>}
        <small>只替换同尺寸原画，不含头像、技能特写和裁剪设置。</small>
      </section>
      <section>
        <h2>画面核对 {original && <small>{original.width} × {original.height} px</small>}</h2>
        <div class="sync-pair">
          {[original?.original, image].map((url, i) => <figure key={i}>
            <div>{url ? <img alt={i ? "新立绘" : "原立绘"} src={url}/> : <span>{i ? "等待选择 PNG" : "等待基线图"}</span>}</div>
            <figcaption>{i ? "替换后" : "原图"}</figcaption>
          </figure>)}
        </div>
        {preview && <details><summary>文件校验 · SHA-256</summary>
          <small>原图　{preview.beforeSha256}</small>
          {preview.sha256 && <small>新图　{preview.sha256}</small>}
        </details>}
      </section>
      <section>
        <h2>资源更新包</h2>
        <div class="sync-versions"><label>当前版本<input readOnly value={defaults?.fromVersion || ""}/></label>
          <span>→</span><label>目标版本<input readOnly value={target}/></label></div>
        <div class="sync-platform"><b>PC · 安卓</b><span>共用资源</span></div>
        <div class="sync-platform"><b>iOS</b><span>候选 · 待验证</span></div>
        <small>不生成 APK 或 IPA。不会覆盖已有版本的交付目录。</small>
        {ready && <div class="sync-pass">已核对原图摘要和新图尺寸。包内含差分资源、版本清单与校验值。</div>}
        {problem && <div role="alert" class="bad">{problem}
          {error && <button onClick={() => { reset(); setRetry(retry + 1); }}>重新校验</button>}
        </div>}
        {receipt ? <>
          <strong class="ok">同步包已生成</strong>
          <small>work/sync-releases/{target}/{receipt.name}</small>
          <details><summary>交付包校验 · {(receipt.packageBytes / 1024).toFixed(1)} KiB</summary>
            <small>SHA-256　{receipt.packageSha256}</small>
          </details>
          <a class="sync-build" download href={receipt.downloadUrl}>保存同步包</a>
        </> : <button class="sync-build" disabled={!ready} onClick={build}>{busy ? "正在生成…" : "生成服主同步包"}</button>}
      </section>
    </div>
  </section>;
}
