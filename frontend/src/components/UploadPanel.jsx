import React, { useRef, useState } from "react";

const ACCEPT = ".txt,.md,.csv,.tsv,.pdf,.png,.jpg,.jpeg,.gif,.webp";

export default function UploadPanel({ apiUrl }) {
  const [items, setItems] = useState([]);
  const inputRef = useRef(null);

  const uploadFile = async (file) => {
    const id = `${file.name}-${Date.now()}`;
    setItems((prev) => [...prev, { id, name: file.name, status: "uploading" }]);
    const form = new FormData();
    form.append("file", file);
    try {
      const res = await fetch(`${apiUrl}/ingest/upload`, { method: "POST", body: form });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      setItems((prev) =>
        prev.map((it) => (it.id === id ? { ...it, status: "done", modality: data.modality, chunks: data.chunks_ingested } : it))
      );
    } catch (e) {
      setItems((prev) => prev.map((it) => (it.id === id ? { ...it, status: "error", error: e.message } : it)));
    }
  };

  return (
    <div className="card">
      <h3>Ingest Documents</h3>
      <input
        ref={inputRef}
        type="file"
        accept={ACCEPT}
        multiple
        onChange={(e) => Array.from(e.target.files || []).forEach(uploadFile)}
      />
      <ul className="upload-list">
        {items.map((it) => (
          <li key={it.id}>
            {it.name} — {it.status === "done" ? `${it.modality} (${it.chunks} chunks)` : it.error || it.status}
          </li>
        ))}
      </ul>
    </div>
  );
}
