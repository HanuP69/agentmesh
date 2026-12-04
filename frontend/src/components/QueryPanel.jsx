import React, { useState } from "react";

export default function QueryPanel({ apiUrl }) {
  const [q, setQ] = useState("");
  const [turns, setTurns] = useState([]);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState(null);

  const runQuery = async () => {
    if (!q.trim()) return;
    const prompt = q;
    setTurns((t) => [...t, { role: "user", content: prompt }]);
    setQ("");
    setLoading(true);
    setErr(null);
    try {
      const res = await fetch(`${apiUrl}/query`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query: prompt, top_k: 5, urgency: 1.0 }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      setTurns((t) => [...t, { role: "assistant", content: data.answer, ...data }]);
    } catch (e) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="card">
      <h3>Query</h3>
      <div className="chat-thread">
        {turns.map((t, i) =>
          t.role === "user" ? (
            <div key={i} className="turn user-turn">{t.content}</div>
          ) : (
            <div key={i} className="turn assistant-turn">
              {t.modalities_used?.length > 0 && (
                <div className="tags">
                  {t.modalities_used.map((m) => <span key={m} className="tag">{m}</span>)}
                </div>
              )}
              <p>{t.content}</p>
              {t.contradictions?.map((c, j) => (
                <div key={j} className="contradiction">⚠ {c}</div>
              ))}
              {t.citations?.map((c, j) => (
                <div key={j} className="citation">
                  <span className="tag">{c.modality}</span>
                  {c.source} — {c.score?.toFixed?.(3)} — {c.snippet}
                </div>
              ))}
            </div>
          )
        )}
      </div>
      {err && <div className="contradiction">Error: {err}</div>}
      <div className="query-box">
        <input
          placeholder="Ask across text, tables, and images..."
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && runQuery()}
        />
        <button onClick={runQuery} disabled={loading}>
          {loading ? "Seeking..." : "Ask"}
        </button>
      </div>
    </div>
  );
}
