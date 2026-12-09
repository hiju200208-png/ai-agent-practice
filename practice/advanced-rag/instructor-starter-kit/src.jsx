import CrudPanel from './CrudPanel.jsx';
import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';

// Turns a fetch outcome into one of: network failure, HTTP response with JSON body, HTTP response without JSON body.
async function callQuery(question, live, token) {
  let response;
  try {
    response = await fetch('/api/query', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(live ? { Authorization: 'Bearer ' + token } : {}) },
      body: JSON.stringify({ question, live }),
    });
  } catch {
    return { kind: 'network', status: null, body: null };
  }
  const text = await response.text();
  let body = null;
  try {
    body = JSON.parse(text);
  } catch {
    body = null;
  }
  return {
    kind: body !== null && typeof body === 'object' ? 'json' : 'non-json',
    status: response.status,
    ok: response.ok,
    traceId: response.headers.get('X-Trace-Id'),
    body,
  };
}

function statusLine(result) {
  if (result.kind === 'network') return '네트워크 오류 — 서버에 연결하지 못했습니다 (HTTP 응답 없음)';
  const label = result.ok ? '성공' : '오류';
  const suffix = result.kind === 'non-json' ? ' · JSON이 아닌 응답 (프록시/플랫폼 오류 가능)' : '';
  return `HTTP ${result.status} · ${label}${suffix}`;
}

async function asJson(response) {
  let body = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  return { kind: body !== null ? 'json' : 'non-json', status: response.status, ok: response.ok, body };
}

// Gate C: one PDF per request. Mock mode sends the PDF in the request body; supabase mode (C-3) asks the API for a
// one-time upload ticket, uploads the PDF straight to the private Storage bucket through the signed URL (the PDF never
// passes through the API function), then asks the API to verify and process it. The ticket secret and signed URL stay
// in this function's memory only and are never displayed.
async function registerPdf(file, token) {
  const auth = { Authorization: 'Bearer ' + token };
  try {
    const policy = await asJson(await fetch('/api/documents/policy'));
    if (policy.body?.upload !== 'signed-url') {
      return await asJson(await fetch('/api/documents', {
        method: 'POST',
        headers: { 'Content-Type': 'application/pdf', 'X-Filename': encodeURIComponent(file.name), ...auth },
        body: file,
      }));
    }
    const ticket = await asJson(await fetch('/api/documents/uploads', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...auth },
      body: JSON.stringify({ filename: file.name, size: file.size }),
    }));
    if (ticket.status !== 201) return ticket;
    const put = await fetch(ticket.body.upload_url, { method: 'PUT', headers: { 'Content-Type': 'application/pdf' }, body: file });
    if (!put.ok) return { kind: 'storage', status: put.status, ok: false, body: { status: 'UPLOAD_FAILED', reason: 'STORAGE_HTTP_' + put.status } };
    return await asJson(await fetch(`/api/documents/uploads/${encodeURIComponent(ticket.body.upload_id)}/complete`, {
      method: 'POST',
      headers: { 'X-Upload-Secret': ticket.body.upload_secret, ...auth },
    }));
  } catch {
    return { kind: 'network', status: null, body: null };
  }
}

function DocumentRegistration() {
  const [file, setFile] = useState(null);
  const [token, setToken] = useState('');
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);

  async function submit(e) {
    e.preventDefault();
    if (!file) return;
    setBusy(true);
    try {
      setResult(await registerPdf(file, token));
    } finally {
      setBusy(false);
    }
  }

  const docStatus = result?.body?.status;
  return (
    <section style={{ marginTop: 32, borderTop: '1px solid #ddd', paddingTop: 16 }}>
      <h2>PDF 등록 (온라인 소량)</h2>
      <p>요청당 PDF 1개. 크기·쪽수 한도를 넘거나 OCR이 필요하면 LOCAL_REQUIRED(로컬 처리 대상)로 안내합니다.</p>
      <form onSubmit={submit}>
        <input type="file" accept="application/pdf,.pdf" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        <input type="password" placeholder="PoC token" value={token} onChange={(e) => setToken(e.target.value)} />
        <button disabled={busy || !file}>{busy ? '처리 중' : '등록'}</button>
      </form>
      {result && (
        <div>
          <p id="doc-status" role="status" data-doc-status={docStatus ?? ''} data-http-status={result.status ?? ''}
             style={{ fontWeight: 600, color: result.ok && docStatus === 'DONE' ? '#14532d' : '#991b1b' }}>
            {result.kind === 'network' ? '네트워크 오류' : `HTTP ${result.status} · ${docStatus ?? '오류'}`}
            {result.body?.reason ? ` · ${result.body.reason}` : ''}
          </p>
          {result.body !== null && <pre id="doc-body" style={{ whiteSpace: 'pre-wrap' }}>{JSON.stringify(result.body, null, 2)}</pre>}
        </div>
      )}
    </section>
  );
}

// ---- Gate D: integrated agent (separate endpoints /api/agent/*; /api/query above is unchanged) ----
async function agentHeaders(live, token, user) {
  if (!live) return { 'X-Agent-User': user || 'instructor' };
  const s = await asJson(await fetch('/api/agent/session', {
    method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
    body: JSON.stringify({ user: user || 'instructor' }),
  }));
  if (!s.ok) throw new Error(`session HTTP ${s.status}`);
  return { 'X-Agent-Session': s.body.session, Authorization: `Bearer ${token}` };
}

async function streamAgent(question, live, headers, onEvent) {
  const r = await fetch('/api/agent/runs/stream', {
    method: 'POST', headers: { 'Content-Type': 'application/json', ...headers },
    body: JSON.stringify({ question, live }),
  });
  if (!r.ok || !r.body) return { status: r.status, body: await r.text() };
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf('\n\n')) >= 0) {
      const block = buf.slice(0, i);
      buf = buf.slice(i + 2);
      const kind = /^event: (.*)$/m.exec(block)?.[1];
      const data = /^data: (.*)$/m.exec(block)?.[1];
      if (kind && data) onEvent(kind, JSON.parse(data));
    }
  }
  return { status: r.status };
}

function AgentPanel() {
  const [question, setQuestion] = useState('');
  const [live, setLive] = useState(false);
  const [token, setToken] = useState('');
  const [user, setUser] = useState('instructor');
  const [nodes, setNodes] = useState([]);
  const [threadId, setThreadId] = useState('');
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [hdrs, setHdrs] = useState(null);

  async function run(e) {
    e.preventDefault();
    setBusy(true); setNodes([]); setResult(null); setError(''); setThreadId('');
    try {
      const h = await agentHeaders(live, token, user);
      setHdrs(h);
      const r = await streamAgent(question, live, h, (kind, data) => {
        if (kind === 'start') setThreadId(data.thread_id);
        else if (kind === 'node') setNodes((n) => [...n, data]);
        else if (kind === 'result') setResult(data);
        else setError(`${kind}: ${JSON.stringify(data)}`);
      });
      if (r.status !== 200) setError(`HTTP ${r.status}`);
    } catch (err) {
      setError(String(err.message || err));
    } finally {
      setBusy(false);
    }
  }

  async function action(kind) {
    if (!threadId || !hdrs) return;
    const q = live ? '?live=true' : '';
    const r = await asJson(await fetch(`/api/agent/runs/${encodeURIComponent(threadId)}${kind === 'status' ? '' : `/${kind}`}${q}`,
      { method: kind === 'status' ? 'GET' : 'POST', headers: hdrs }));
    if (kind === 'status' || !r.ok) setError(`${kind}: HTTP ${r.status} ${JSON.stringify(r.body)}`);
    else setResult(r.body);
  }

  const synthetic = (result?.materials ?? []).some((m) => m.material === 'synthetic');
  const unclassified = (result?.materials ?? []).some((m) => m.material === 'unclassified');
  return (
    <section style={{ marginTop: 32, borderTop: '1px solid #ddd', paddingTop: 16 }}>
      <h2>Agent 모드 (LangGraph · 근거 검증 · 체크포인트)</h2>
      <p>복합 질문은 하위 질문으로 나뉘어 검색 서브에이전트가 병렬 실행됩니다. 근거 검증을 통과하지 못하면 답변을 보류합니다.</p>
      <form onSubmit={run}>
        <textarea id="agent-question" required maxLength={1000} value={question} onChange={(e) => setQuestion(e.target.value)} style={{ width: '100%' }} />
        <p>
          <label><input type="checkbox" checked={live} onChange={(e) => setLive(e.target.checked)} /> LIVE (승인된 환경만)</label>{' '}
          <input placeholder="사용자" value={user} onChange={(e) => setUser(e.target.value)} />{' '}
          {live && <input type="password" placeholder="PoC token" value={token} onChange={(e) => setToken(e.target.value)} />}
        </p>
        <button id="agent-run" disabled={busy}>{busy ? '실행 중' : 'Agent 실행'}</button>{' '}
        <button type="button" disabled={!threadId} onClick={() => action('status')}>상태</button>{' '}
        <button type="button" disabled={!threadId || !busy} onClick={() => action('cancel')}>취소</button>{' '}
        <button type="button" disabled={!threadId || busy} onClick={() => action('resume')}>재개</button>
      </form>
      {threadId && <p style={{ fontSize: 12 }}>thread_id={threadId}</p>}
      {nodes.length > 0 && (
        <ol id="agent-nodes" style={{ fontSize: 13 }}>
          {nodes.map((n, i) => <li key={i}>{n.node}{n.status ? ` · ${n.status}` : ''}</li>)}
        </ol>
      )}
      {error && <p role="alert" style={{ color: '#991b1b' }}>{error}</p>}
      {result && (
        <div>
          <p id="agent-status" role="status" data-status={result.status} data-decision={result.decision ?? ''}
             style={{ fontWeight: 600, color: result.status === 'DONE' ? '#14532d' : '#991b1b' }}>
            {result.status} · {result.decision ?? '-'}{result.reason ? ` · ${result.reason}` : ''}
            {result.qtype ? ` · ${result.qtype} (서브에이전트 ${result.subagents?.length ?? 0})` : ''}
          </p>
          {synthetic && (
            <p id="agent-material-notice" role="note" style={{ background: '#fef3c7', padding: '0.5rem', fontWeight: 600 }}>
              합성 교육 자료를 근거로 한 답변입니다. 실제 법령이나 산업안전 기준이 아닙니다.
            </p>
          )}
          {unclassified && (
            <p role="note" style={{ background: '#e0e7ff', padding: '0.5rem' }}>분류되지 않은 자료가 포함되어 있습니다. 실제 기준으로 간주하지 마십시오.</p>
          )}
          {result.answer && <p id="agent-answer" style={{ whiteSpace: 'pre-wrap' }}>{result.answer}</p>}
          {(result.unanswered ?? []).length > 0 && <p>근거가 없어 답하지 못한 부분: {result.unanswered.join(', ')}</p>}
          <details><summary>근거·검증·사용량</summary>
            <pre id="agent-body" style={{ whiteSpace: 'pre-wrap', fontSize: 12 }}>
              {JSON.stringify({ sources: result.sources, verification: result.verification, usage: result.usage,
                                subagents: result.subagents, context: result.context }, null, 2)}
            </pre>
          </details>
        </div>
      )}
    </section>
  );
}

function App() {
  const [question, setQuestion] = useState('');
  const [live, setLive] = useState(false);
  const [token, setToken] = useState('');
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);

  async function ask(e) {
    e.preventDefault();
    setBusy(true);
    try {
      setResult(await callQuery(question, live, token));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main
      style={{
        maxWidth: 720,
        margin: '40px auto',
        padding: 24,
        fontFamily: 'system-ui',
        backgroundColor: '#eff6ff',
      }}
    >
      <h1>나의 산업안전 AI</h1>
      <p>교육용 파일럿 · 현장 안전 판단을 대체하지 않습니다.</p>

      <form onSubmit={ask}>
        <textarea
          required
          maxLength={1000}
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          style={{ width: '100%' }}
        />

        <p>
          <label>
            <input
              type="checkbox"
              checked={live}
              onChange={(e) => setLive(e.target.checked)}
            />
            {' LIVE (승인된 환경만)'}
          </label>
        </p>

        {live && (
          <input
            type="password"
            placeholder="PoC token"
            value={token}
            onChange={(e) => setToken(e.target.value)}
          />
        )}

        <button disabled={busy}>
          {busy ? '실행 중' : '질문'}
        </button>
      </form>

      {result && (
        <section>
          <p
            id="status"
            role="status"
            data-kind={result.kind}
            data-http-status={result.status ?? ''}
            style={{
              fontWeight: 600,
              color: result.ok ? '#14532d' : '#991b1b',
            }}
          >
            {statusLine(result)}
            {result.traceId ? ` · trace_id=${result.traceId}` : ''}
          </p>

          {(result.body?.materials ?? []).filter(
            (m) => m.material === 'synthetic'
          ).length > 0 && (
            <p
              id="material-notice"
              role="note"
              style={{
                background: '#fef3c7',
                padding: '0.5rem',
                fontWeight: 600,
              }}
            >
              합성 교육 자료를 근거로 한 답변입니다.
              실제 법령이나 산업안전 기준이 아닙니다.

              {[
                ...new Set(
                  result.body.materials
                    .filter((m) => m.notice)
                    .map((m) => m.notice)
                ),
              ].map((notice) => (
                <span
                  key={notice}
                  style={{
                    display: 'block',
                    fontWeight: 400,
                  }}
                >
                  문서 고지: {notice}
                </span>
              ))}
            </p>
          )}

          <section aria-label="검색 후보 근거">
            <h2>검색 후보 근거</h2>

            {Array.isArray(result.body?.sources) &&
            result.body.sources.length > 0 ? (
              <ul>
                {result.body.sources.map((source, index) => (
                  <li key={source.id ?? index}>
                    {source.source ?? '출처 미확인'}
                    {' · 페이지 '}
                    {source.page ?? '미확인'}
                  </li>
                ))}
              </ul>
            ) : (
              <p>표시할 검색 후보가 없습니다.</p>
            )}
          </section>

          {result.body !== null && (
            <pre
              id="body"
              style={{ whiteSpace: 'pre-wrap' }}
            >
              {JSON.stringify(result.body, null, 2)}
            </pre>
          )}
        </section>
      )}

      <AgentPanel />
      <DocumentRegistration />
      <CrudPanel />
    </main>
  );
}

createRoot(document.getElementById('root')).render(<App />);

