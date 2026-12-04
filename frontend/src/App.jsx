import React, { useEffect, useState } from "react";
import QueryPanel from "./components/QueryPanel.jsx";
import StatusDashboard from "./components/StatusDashboard.jsx";
import UploadPanel from "./components/UploadPanel.jsx";

const API_URL = import.meta.env.VITE_API_URL || "http://localhost:8000";

export default function App() {
  const [status, setStatus] = useState(null);
  const [connError, setConnError] = useState(false);

  useEffect(() => {
    let es;
    try {
      es = new EventSource(`${API_URL}/stream/status`);
      es.onmessage = (e) => {
        setConnError(false);
        setStatus(JSON.parse(e.data));
      };
      es.onerror = () => setConnError(true);
    } catch {
      setConnError(true);
    }
    return () => es && es.close();
  }, []);

  return (
    <div className="app">
      <header className="header">
        <h1>AgentMesh</h1>
        <p className="subtitle">
          Distributed Multi-Agent Multimodal RAG ·{" "}
          {connError ? "backend unreachable" : "live via SSE"}
        </p>
      </header>

      <main className="main-grid">
        <section className="left-col">
          <UploadPanel apiUrl={API_URL} />
          <QueryPanel apiUrl={API_URL} />
        </section>
        <section className="right-col">
          <StatusDashboard status={status} />
        </section>
      </main>
    </div>
  );
}
