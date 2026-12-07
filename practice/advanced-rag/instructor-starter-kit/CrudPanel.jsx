import React, { useState } from 'react';

export default function CrudPanel() {

  const [token, setToken] = useState('');
  const [content, setContent] = useState('');
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);

  async function submit(e) {

    e.preventDefault();

    if (!token.trim() || !content.trim() || busy) return;

    setBusy(true);
    setResult(null);

    try {

      const response = await fetch('/api/crud', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': 'Bearer ' + token
        },
        body: JSON.stringify({
          content: content
        })
      });

      const body = await response.json().catch(() => null);

      setResult({
        ok: response.ok,
        status: response.status,
        body: body
      });

      if (response.status === 201) {
        setContent('');
      }

    } catch {

      setResult({
        ok: false,
        status: null,
        body: {
          detail: 'Network connection failed'
        }
      });

    } finally {

      setBusy(false);

    }
  }

  return (
    <section style={{
      marginTop: 32,
      borderTop: '1px solid #ddd',
      paddingTop: 16
    }}>

      <h2>Supabase INSERT Test</h2>

      <p>Insert data into your personal database schema.</p>

      <form onSubmit={submit}>

        <p>CRUD API Token</p>

        <input
          type="password"
          autoComplete="off"
          required
          placeholder="Enter your CRUD token"
          value={token}
          onChange={(e) => setToken(e.target.value)}
          style={{
            width: '100%',
            padding: 8,
            boxSizing: 'border-box'
          }}
        />

        <p>Content</p>

        <textarea
          required
          maxLength={1000}
          rows={4}
          placeholder="Enter test data"
          value={content}
          onChange={(e) => setContent(e.target.value)}
          style={{
            width: '100%',
            boxSizing: 'border-box'
          }}
        />

        <p>
          <button
            disabled={busy || !token.trim() || !content.trim()}
          >
            {busy ? 'Processing...' : 'INSERT'}
          </button>
        </p>

      </form>

      {result && (
        <section>

          <p
            role="status"
            style={{
              fontWeight: 600,
              color: result.ok ? '#14532d' : '#991b1b'
            }}
          >
            {result.ok ? 'INSERT PASS' : 'INSERT FAIL'}
            {' - HTTP '}
            {result.status ?? 'Network Error'}
          </p>

          <pre style={{
            whiteSpace: 'pre-wrap',
            background: '#f5f5f5',
            padding: 12
          }}>
            {JSON.stringify(result.body, null, 2)}
          </pre>

        </section>
      )}

    </section>
  );
}
