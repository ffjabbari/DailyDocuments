import { useCallback, useEffect, useState } from 'react'

// DailyDocuments version 1a (Docs/007): a Finder and writing assistant around Fred's Google Docs, Sheets and PDFs.
// Files open in Google's own editor. The agent creates new files, comments and copies; it never edits or shares an existing file.
const API = '/docs2/dailydocuments/api'
const KINDS = [['', 'All'], ['doc', 'Docs'], ['sheet', 'Sheets'], ['pdf', 'PDFs'], ['word', 'Word'], ['excel', 'Excel']]
const ICON = { doc: '📄', sheet: '📊', pdf: '📕', word: '📘', excel: '📗', other: '📁' }

async function call(method, path, body) {
  let r
  try {
    r = await fetch(API + path, { method, credentials: 'same-origin', headers: body ? { 'content-type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined })
  } catch { throw new Error('signin') }
  if (r.redirected || r.status === 401) throw new Error('signin')
  const data = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(data.error || `error ${r.status}`)
  return data
}

function ago(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  const thisYear = d.getFullYear() === new Date().getFullYear()
  return thisYear ? d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
    : d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
}

function Connect({ status }) {
  if (!status.setup) return (
    <section className="panel"><h2>Set up Google once</h2>
      <p>DailyDocuments needs your own Google sign-in app first. Follow Docs2 card 056, section "DailyDocuments: connect Google", then come back here.</p></section>)
  return (
    <section className="panel connect"><h2>Connect Google</h2>
      <p>DailyDocuments lists and searches your Drive, creates new files, adds comments and makes copies. It never changes or shares an existing file.</p>
      <a className="btn" href={`${API}/google/start`}>Connect Google</a></section>)
}

function Create({ status, onDone, setError, setNotice }) {
  const [mode, setMode] = useState('draft')
  const [kind, setKind] = useState('doc')
  const [template, setTemplate] = useState('blank')
  const [title, setTitle] = useState('')
  const [text, setText] = useState('')
  const [data, setData] = useState('')
  const [busy, setBusy] = useState(false)
  async function go() {
    setBusy(true)
    try {
      let f
      if (mode === 'new') f = await call('POST', '/new', { kind, template, title })
      else if (mode === 'draft') f = await call('POST', '/draft', { instruction: text })
      else f = await call('POST', '/sheet', { instruction: text, data })
      setNotice(<>Created <a href={f.url} target="_blank" rel="noreferrer">{f.title}</a>{f.sources?.length ? ` from ${f.sources.length} of your notes and documents` : ''}.</>)
      setTitle(''); setText(''); setData(''); onDone()
      window.open(f.url, '_blank', 'noopener')
    } catch (e) { setError(e.message) } finally { setBusy(false) }
  }
  const tpl = status.templates?.[kind] || ['blank']
  return (
    <section className="panel">
      <div className="bar"><h2>Create</h2>
        {[['draft', 'Draft a document'], ['new', 'New from template'], ['sheet', 'Sheet from text']].map(([m, l]) =>
          <button key={m} className={mode === m ? '' : 'ghost'} onClick={() => setMode(m)}>{l}</button>)}
      </div>
      {mode === 'draft' && <div className="row"><input value={text} onChange={(e) => setText(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && go()}
        placeholder="A one-page proposal for Alex from my notes on the Moodle demo" aria-label="What to draft" />
        <button onClick={go} disabled={busy || !text.trim()}>{busy ? 'Drafting…' : 'Draft'}</button></div>}
      {mode === 'new' && <div className="row">
        <select value={kind} onChange={(e) => { setKind(e.target.value); setTemplate('blank') }} aria-label="Kind"><option value="doc">Google Doc</option><option value="sheet">Google Sheet</option></select>
        <select value={template} onChange={(e) => setTemplate(e.target.value)} aria-label="Template">{tpl.map((t) => <option key={t}>{t}</option>)}</select>
        <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Title" aria-label="Title" />
        <button onClick={go} disabled={busy}>{busy ? 'Creating…' : 'Create'}</button></div>}
      {mode === 'sheet' && <>
        <div className="row"><input value={text} onChange={(e) => setText(e.target.value)} placeholder="AWS costs by month" aria-label="What sheet" /></div>
        <textarea value={data} onChange={(e) => setData(e.target.value)} rows={3} placeholder="Paste the data or a list (optional)" aria-label="Data" />
        <div className="row small"><button onClick={go} disabled={busy || !text.trim()}>{busy ? 'Making…' : 'Make sheet'}</button></div></>}
      <p className="muted">New files go to your Google Drive and open in Google's editor.</p>
    </section>
  )
}

function Ask({ setError, file, clear }) {
  const [q, setQ] = useState('')
  const [a, setA] = useState(null)
  const [busy, setBusy] = useState(false)
  async function go() {
    if (!q.trim()) return
    setBusy(true); setA(null)
    try { setA(await call('POST', '/ask', { question: q, file_id: file?.id })) } catch (e) { setError(e.message) } finally { setBusy(false) }
  }
  return (
    <section className="panel">
      <div className="bar"><h2>Ask {file ? <>“{file.title}”</> : 'your documents'}</h2>{file && <button className="link" onClick={clear}>ask all instead</button>}</div>
      <div className="row"><input value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && go()} placeholder="What does the bank contract say about termination?" aria-label="Question" />
        <button onClick={go} disabled={busy}>{busy ? 'Reading…' : 'Ask'}</button></div>
      {a && <div className="answer"><p>{a.answer}</p>
        {a.sources.length > 0 && <p className="sources">From: {a.sources.map((s) => <a key={s.marker} href={s.url} target="_blank" rel="noreferrer">[{s.marker}] {s.title}</a>)}</p>}</div>}
    </section>
  )
}

function Result({ r, close }) {
  if (!r) return null
  return (
    <div className="result">
      <div className="bar"><b>{r.title}</b><button className="link" onClick={close}>close</button></div>
      {r.bullets && <><ul>{r.bullets.map((b, i) => <li key={i}>{b}</li>)}</ul>{r.needs_you && <p><b>Needs you:</b> {r.needs_you}</p>}</>}
      {r.reply && <p>{r.reply} {r.url && <a href={r.url} target="_blank" rel="noreferrer">Open</a>}</p>}
      {r.old && <div className="diff"><p className="old">{r.old}</p><p className="new">{r.new}</p>{r.why && <p className="muted">{r.why}</p>}</div>}
    </div>
  )
}

function FileRow({ f, act, onAsk, busy }) {
  return (
    <li className="file">
      <span className="icon" aria-hidden="true">{ICON[f.kind] || ICON.other}</span>
      <div className="main">
        <a className="title" href={f.url} target="_blank" rel="noreferrer">{f.title || '(untitled)'}</a>
        <div className="meta">{ago(f.modified)}{!f.mine && f.owner ? ` · ${f.owner}` : ''}
          {f.comments > 0 && <span className="badge">{f.comments} comment{f.comments > 1 ? 's' : ''} for you</span>}
          {f.link?.startsWith('dailynotes:note:') && <a className="note-link" href={`/docs2/dailynotes/#note-${f.link.split(':')[2]}`}>from a note</a>}</div>
      </div>
      <div className="actions">
        <button className="link" disabled={busy} onClick={() => act(f, 'summary')}>Summarize</button>
        <button className="link" onClick={() => onAsk(f)}>Ask</button>
        {f.kind === 'doc' && <button className="link" disabled={busy} onClick={() => act(f, 'propose')}>Propose change</button>}
        {(f.kind === 'doc' || f.kind === 'sheet') && <button className="link" disabled={busy} onClick={() => act(f, 'pdf')}>PDF</button>}
      </div>
    </li>
  )
}

export default function App() {
  const [status, setStatus] = useState(null)
  const [files, setFiles] = useState([])
  const [kind, setKind] = useState('')
  const [q, setQ] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState(() => ({ connected: 'Google connected. Your files are being listed; this takes a minute the first time.',
    cancelled: 'Google sign-in was cancelled.', expired: 'That sign-in link expired. Try Connect Google again.' })[new URLSearchParams(window.location.search).get('google')] || '')
  const [askFile, setAskFile] = useState(null)
  const [result, setResult] = useState(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      const st = await call('GET', '/status'); setStatus(st)
      if (st.connected) setFiles(await call('GET', `/files?kind=${kind}${q.trim() ? `&q=${encodeURIComponent(q)}` : ''}`))
      setError('')
    } catch (e) { setError(e.message) }
  }, [kind, q])
  useEffect(() => { const t = setTimeout(load, q ? 350 : 0); return () => clearTimeout(t) }, [load, q])
  useEffect(() => { if (notice.startsWith?.('Google connected')) { const t = setInterval(load, 15000); setTimeout(() => clearInterval(t), 120000); return () => clearInterval(t) } }, [])  // eslint-disable-line react-hooks/exhaustive-deps

  async function act(f, what) {
    let body = {}
    if (what === 'propose') {
      const instruction = prompt(`What should change in “${f.title}”? (for example: make the summary shorter)`)
      if (!instruction) return
      const copy = confirm('OK: make a copy with the change made.\nCancel: add a comment with the proposed wording instead.')
      body = { instruction, mode: copy ? 'copy' : 'comment' }
    }
    setBusy(true); setResult({ title: `${f.title}: working…` })
    try {
      const r = await call('POST', `/files/${f.id}/${what}`, body)
      setResult({ ...r, title: `${f.title}: ${{ summary: 'summary', propose: 'proposed change', pdf: 'PDF' }[what]}` })
      if (what !== 'summary') load()
    } catch (e) { setResult(null); setError(e.message) } finally { setBusy(false) }
  }
  async function refresh() { try { setNotice((await call('POST', '/refresh')).reply); setTimeout(load, 20000) } catch (e) { setError(e.message) } }
  async function disconnect() {
    if (!confirm('Disconnect Google? The list is cleared; your files in Google are not touched.')) return
    try { setNotice((await call('POST', '/disconnect')).reply); load() } catch (e) { setError(e.message) }
  }

  return (
    <>
      <nav className="topnav"><a href="/">← FFJ Consulting</a><span className="title">DailyDocuments</span>
        <span><a href="/docs2/dailycalendar/">DailyCalendar</a> · <a href="/docs2/dailynotes/">DailyNotes</a> · <a href="/docs2/dailytasks/">Daily Tasks</a></span></nav>
      <main className="wrap">
        {error === 'signin' ? <div className="error">Your sign-in has expired. <a href="/docs2/dailydocuments/">Sign in again</a>.</div>
          : error && <div className="error">{error} <button className="link" onClick={() => setError('')}>dismiss</button></div>}
        {notice && <div className="notice">{notice} <button className="link" onClick={() => setNotice('')}>dismiss</button></div>}
        {!status ? <p className="muted">Loading…</p> : !status.connected ? <Connect status={status} /> : <>
          <Create status={status} onDone={load} setError={setError} setNotice={setNotice} />
          <Ask setError={setError} file={askFile} clear={() => setAskFile(null)} />
          <section className="panel">
            <div className="bar">
              <h2>Files</h2>
              <input className="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search by meaning or words" aria-label="Search" />
              <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Kind">{KINDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
              <button className="ghost" onClick={refresh}>Refresh</button>
            </div>
            <Result r={result} close={() => setResult(null)} />
            {files.length === 0 ? <p className="muted">{q ? 'No files match.' : 'No files yet. The first listing takes a minute after connecting.'}</p>
              : <ul className="files">{files.map((f) => <FileRow key={f.id} f={f} act={act} busy={busy} onAsk={(x) => { setAskFile(x); window.scrollTo({ top: 0, behavior: 'smooth' }) }} />)}</ul>}
            <p className="muted small">{status.files} files · last checked {ago(status.last_sync) || 'not yet'} · <button className="link" onClick={disconnect}>Disconnect Google</button></p>
          </section>
        </>}
        <footer>DailyDocuments · part of the Daily suite · your files stay in Google Drive; this page keeps an index to find them</footer>
      </main>
    </>
  )
}
