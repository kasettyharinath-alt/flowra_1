import CanvasControls from './CanvasControls.jsx';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Background,
  MarkerType,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesInitialized,
  useNodesState,
  useReactFlow,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import ChatThreadNode, { CanvasContext } from './ChatThreadNode.jsx';
import { layout } from './layout.js';
import NodeDetailModal from './NodeDetailModal.jsx';

const nodeTypes = { chatThread: ChatThreadNode };
const edgeOptions = { type: 'default', markerEnd: { type: MarkerType.ArrowClosed } };

const API_BASE = (import.meta.env.VITE_API_URL || '').replace(/\/+$/, '');
const apiUrl = (path) => `${API_BASE}${path.startsWith('/') ? path : `/${path}`}`;

async function request(method, url, body) {
  const res = await fetch(apiUrl(url), {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body && JSON.stringify(body),
  });
  if (!res.ok) {
    const { detail } = await res.json().catch(() => ({}));
    throw new Error(typeof detail === 'string' ? detail : res.statusText);
  }
  return res.json();
}
const post = (url, body) => request('POST', url, body);

function NewThread({ onStart }) {
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const field = useRef(null);

  useEffect(() => {
    field.current.style.height = 'auto'; // also shrinks it back after a send
    field.current.style.height = `${field.current.scrollHeight}px`;
  }, [text]);

  const submit = async () => {
    const value = text.trim();
    if (!value || busy) return;
    setBusy(true);
    setError(null);
    try {
      await onStart(value);
      setText('');
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="start">
      <div className="start-bar">
        <textarea
          ref={field}
          rows={1}
          value={text}
          disabled={busy}
          placeholder="Start a new conversation..."
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              submit();
            }
          }}
        />
        <button type="button" className="primary" onClick={submit} disabled={busy || !text.trim()}>
          {busy ? 'Starting…' : 'Start'}
        </button>
      </div>
      {error && <p className="start-error" role="alert">{error}</p>}
    </div>
  );
}

function Canvas() {
  const [nodes, setNodes, onNodesChange] = useNodesState([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState([]);
  const { fitView, getViewport, setViewport } = useReactFlow();
  const wrap = useRef(null);
  const initialized = useNodesInitialized();
  const fitted = useRef(false);
  const [selectedId, setSelectedId] = useState(null);
  const selected = nodes.find((n) => n.id === selectedId); // derived, so it never goes stale
  const onNodeClick = useCallback((e, n) => {
    if (!e.target.closest('button, input, textarea, summary, .pop') && !window.getSelection()?.toString()) setSelectedId(n.id);
  }, []);
  const focusNode = useCallback(
    (id) => {
      setSelectedId(null);
      fitView({ nodes: [{ id }], duration: 300, maxZoom: 1 });
    },
    [fitView],
  );

  // Refs hold the latest graph so concurrent async completions never merge into stale state.
  const nodesRef = useRef(nodes);
  const edgesRef = useRef(edges);
  nodesRef.current = nodes;
  edgesRef.current = edges;

  // Merge a server response (whole graph + `thread_id` of the thread the request touched).
  // Only that thread's data is overwritten; other nodes keep their current state, so a response
  // computed before another request finished can never roll it back. Nothing is ever deleted.
  const commit = useCallback(
    (res, anchorId) => {
      const byId = new Map(nodesRef.current.map((n) => [n.id, n]));
      for (const n of res.nodes) {
        const prev = byId.get(n.id);
        if (!prev || n.id === res.thread_id) byId.set(n.id, { ...prev, ...n, position: prev?.position ?? n.position });
      }
      const edgeById = new Map(edgesRef.current.map((e) => [e.id, e]));
      for (const e of res.edges) edgeById.set(e.id, e);

      const nextEdges = [...edgeById.values()];
      const laidOut = layout([...byId.values()], nextEdges, anchorId);
      nodesRef.current = laidOut;
      edgesRef.current = nextEdges;
      setNodes(laidOut);
      setEdges(nextEdges);
    },
    [setNodes, setEdges],
  );

  const sendMessage = useCallback(
    (threadId, content) => post(`/api/threads/${threadId}/messages`, { content }).then((r) => commit(r, threadId)),
    [commit],
  );
  const forkThread = useCallback(
    (parentId) => post('/api/threads', { parent_id: parentId }).then((r) => commit(r, parentId)),
    [commit],
  );
  const startThread = useCallback(
    (content) => post('/api/threads', { content }).then((r) => commit(r, null)),
    [commit],
  );
  const deleteThread = useCallback(
    async (threadId) => {
      const res = await fetch(apiUrl(`/api/threads/${threadId}`), {
        method: 'DELETE',
      });

      if (!res.ok) {
        const { detail } = await res.json().catch(() => ({}));
        throw new Error(
          typeof detail === 'string'
            ? detail
            : res.statusText
        );
      }

      const graph = await res.json();

      const alive = new Set(
        graph.nodes.map((node) => node.id)
      );

      const nextNodes = nodesRef.current.filter(
        (node) => alive.has(node.id)
      );

      const nextEdges = edgesRef.current.filter(
        (edge) =>
          alive.has(edge.source) &&
          alive.has(edge.target)
      );

      nodesRef.current = nextNodes;
      edgesRef.current = nextEdges;

      const laidOut = layout(
        nextNodes,
        nextEdges,
        null
      );

      nodesRef.current = laidOut;
      edgesRef.current = nextEdges;

      setNodes(laidOut);
      setEdges(nextEdges);
    },
    [setNodes, setEdges]
  );

  useEffect(() => {
    fetch(apiUrl('/api/graph'))
      .then((r) => r.json())
      .then((g) => commit({ ...g, thread_id: null }))
      .catch(console.error);
  }, [commit]);

  // Fit once on first load; later layouts never move the camera.
  useEffect(() => {
    if (initialized && nodes.length && !fitted.current) {
      fitted.current = true;
      fitView({ padding: 0.2, maxZoom: 1 });
    }
  }, [initialized, nodes.length, fitView]);

  // Figma-style zoom: Ctrl/Cmd+wheel and trackpad pinch, exponential, cursor-anchored, applied instantly once per frame.
  useEffect(() => {
    const el = wrap.current;
    let raf = 0, acc = 0, px = 0, py = 0, idle = 0;
    const flush = () => {
      raf = 0;
      const { x, y, zoom } = getViewport();
      const z = Math.min(2, Math.max(0.2, zoom * Math.exp(acc)));
      acc = 0;
      const r = el.getBoundingClientRect();
      const cx = px - r.left, cy = py - r.top, k = z / zoom;
      setViewport({ x: cx - (cx - x) * k, y: cy - (cy - y) * k, zoom: z });
    };
    const onWheel = (e) => {
      if (!e.ctrlKey && !e.metaKey) return; // plain wheel keeps panning / scrolling cards
      e.preventDefault();
      e.stopPropagation(); // capture phase: React Flow's slower d3 handler never sees it
      const d = Math.max(-100, Math.min(100, e.deltaMode === 1 ? e.deltaY * 33 : e.deltaY));
      acc -= d * (Math.abs(d) < 50 ? 0.012 : 0.004); // pinch sends small deltas, mouse notches send ~100
      px = e.clientX;
      py = e.clientY;
      el.classList.add('zooming');
      clearTimeout(idle);
      idle = setTimeout(() => el.classList.remove('zooming'), 150);
      raf ||= requestAnimationFrame(flush);
    };
    el.addEventListener('wheel', onWheel, { passive: false, capture: true });
    return () => {
      el.removeEventListener('wheel', onWheel, { capture: true });
      cancelAnimationFrame(raf);
      clearTimeout(idle);
    };
  }, [getViewport, setViewport]);

  const context = useMemo(() => ({ sendMessage, forkThread, deleteThread }), [sendMessage, forkThread, deleteThread]);

  return (
    <CanvasContext.Provider value={context}>
      <div
        ref={wrap}
        style={{
          width: '100%',
          height: '100%',
        }}
      >
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          preventScrolling={false}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          onNodeClick={onNodeClick}
          defaultEdgeOptions={edgeOptions}
          nodesDraggable={false}
          nodesConnectable={false}
          elementsSelectable={false}
          deleteKeyCode={null}
          minZoom={0.2}
          maxZoom={2}
          panOnScroll
          panOnScrollSpeed={1.5}
          onlyRenderVisibleElements
          zoomOnScroll={false}
          panOnDrag={[1, 2]}
          colorMode="system"
          proOptions={{ hideAttribution: true }}
        >
          <Background gap={24} />

          <CanvasControls />
        </ReactFlow>
      </div>
      <NewThread onStart={startThread} />
      {selected && (
        <NodeDetailModal
          node={selected}
          onClose={() => setSelectedId(null)}
          onFork={forkThread}
          onSelect={focusNode}
        />
      )}
    </CanvasContext.Provider>
  );
}

export default function App() {
  return (
    <ReactFlowProvider>
      <Canvas />
    </ReactFlowProvider>
  );
}