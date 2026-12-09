import { useEffect, useRef, useState } from 'react';
import { api, type LoginProfile } from '../api';
import { go } from '../App';

// Must match LIVE_VIEWPORT in backend/app/livebrowser.py
const VIEW_W = 1280;
const VIEW_H = 800;
const BUTTONS = ['left', 'middle', 'right'];
// Keys the remote browser can't use
const IGNORED_KEYS = new Set(['Dead', 'Process', 'Unidentified', 'Compose']);

type Status = 'starting' | 'live' | 'saving' | 'closed' | 'error';

/** A real browser running on our server, shown live so the user can log in. */
export default function LiveBrowser({ profileId }: { profileId: number }) {
  const [profile, setProfile] = useState<LoginProfile | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [status, setStatus] = useState<Status>('starting');
  const [message, setMessage] = useState<string | null>(null);
  const [url, setUrl] = useState('');
  const [urlDraft, setUrlDraft] = useState<string | null>(null);
  const screen = useRef<HTMLImageElement>(null);
  const surface = useRef<HTMLDivElement>(null);
  const socket = useRef<WebSocket | null>(null);
  const saved = useRef(false);

  const send = (msg: object) => {
    if (socket.current?.readyState === WebSocket.OPEN) socket.current.send(JSON.stringify(msg));
  };

  // Start the remote browser and connect to it
  useEffect(() => {
    let sid: string | null = null;
    let cancelled = false;
    let lastFrameUrl: string | null = null;

    (async () => {
      try {
        const profiles = await api.listProfiles();
        if (cancelled) return;
        setProfile(profiles.find((p) => p.id === profileId) ?? null);
        const session = await api.startLoginSession(profileId);
        sid = session.id;
        if (cancelled) return void api.closeLoginSession(sid);
        setSessionId(sid);

        const ws = new WebSocket(api.loginSocketUrl(sid));
        ws.binaryType = 'blob';
        socket.current = ws;
        ws.onopen = () => {
          setStatus('live');
          surface.current?.focus();
        };
        ws.onmessage = (e) => {
          if (e.data instanceof Blob) {
            const next = URL.createObjectURL(e.data);
            if (screen.current) screen.current.src = next;
            if (lastFrameUrl) URL.revokeObjectURL(lastFrameUrl);
            lastFrameUrl = next;
            return;
          }
          const event = JSON.parse(e.data);
          if (event.type === 'nav') setUrl(event.url);
          if (event.type === 'error') setMessage(event.message);
          if (event.type === 'closed' && !saved.current) {
            setStatus('closed');
            setMessage('The browser was closed after being idle. Start again to continue.');
          }
        };
        ws.onclose = () => setStatus((s) => (s === 'live' ? 'closed' : s));
      } catch (e) {
        if (!cancelled) {
          setStatus('error');
          setMessage((e as Error).message);
        }
      }
    })();

    return () => {
      cancelled = true;
      socket.current?.close();
      if (sid && !saved.current) api.closeLoginSession(sid).catch(() => {});
      if (lastFrameUrl) URL.revokeObjectURL(lastFrameUrl);
    };
  }, [profileId]);

  // Mouse wheel needs a non-passive listener to stop the panel itself scrolling
  useEffect(() => {
    const el = surface.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const p = point(e);
      if (p) send({ type: 'wheel', ...p, dx: e.deltaX, dy: e.deltaY });
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  });

  /** Convert a position on the displayed image to the remote browser's pixels. */
  const point = (e: { clientX: number; clientY: number }) => {
    const img = screen.current;
    if (!img) return null;
    const r = img.getBoundingClientRect();
    if (!r.width) return null;
    return {
      x: Math.round(((e.clientX - r.left) * VIEW_W) / r.width),
      y: Math.round(((e.clientY - r.top) * VIEW_H) / r.height),
    };
  };

  // Mouse moves are frequent; send at most one per animation frame
  const pendingMove = useRef<{ x: number; y: number } | null>(null);
  const onMouseMove = (e: React.MouseEvent) => {
    const p = point(e);
    if (!p) return;
    if (!pendingMove.current) {
      requestAnimationFrame(() => {
        if (pendingMove.current) send({ type: 'mouse', action: 'move', ...pendingMove.current });
        pendingMove.current = null;
      });
    }
    pendingMove.current = p;
  };

  const onMouseButton = (action: 'down' | 'up') => (e: React.MouseEvent) => {
    e.preventDefault();
    surface.current?.focus();
    const p = point(e);
    if (p) send({ type: 'mouse', action, button: BUTTONS[e.button] ?? 'left', ...p });
  };

  const onKey = (action: 'down' | 'up') => (e: React.KeyboardEvent) => {
    // Let Ctrl/Cmd+V through so the paste event below delivers the user's clipboard
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'v') return;
    e.preventDefault();
    if (IGNORED_KEYS.has(e.key)) return;
    send({ type: 'key', action, key: e.key });
  };

  const onPaste = (e: React.ClipboardEvent) => {
    e.preventDefault();
    const text = e.clipboardData.getData('text');
    if (text) send({ type: 'text', text });
  };

  const save = async () => {
    if (!sessionId) return;
    setStatus('saving');
    try {
      saved.current = true;
      await api.saveLoginSession(sessionId);
      go('/logins');
    } catch (e) {
      saved.current = false;
      setStatus('live');
      setMessage((e as Error).message);
    }
  };

  return (
    <div className="live">
      <div className="live-bar">
        <button className="btn small" onClick={() => go('/logins')}>
          ← Cancel
        </button>
        <button className="btn small" onClick={() => send({ type: 'back' })} disabled={status !== 'live'} title="Back">
          ◀
        </button>
        <button className="btn small" onClick={() => send({ type: 'reload' })} disabled={status !== 'live'} title="Reload">
          ⟳
        </button>
        <form
          className="live-url"
          onSubmit={(e) => {
            e.preventDefault();
            if (urlDraft) send({ type: 'navigate', url: urlDraft });
            setUrlDraft(null);
            surface.current?.focus();
          }}
        >
          <input
            value={urlDraft ?? url}
            onChange={(e) => setUrlDraft(e.target.value)}
            onBlur={() => setUrlDraft(null)}
            disabled={status !== 'live'}
            aria-label="Address"
          />
        </form>
        <button className="btn primary" onClick={save} disabled={status !== 'live'}>
          {status === 'saving' ? 'Saving…' : "I'm logged in, save"}
        </button>
      </div>

      <div className="live-help">
        <strong>{profile?.name ?? 'Login'}</strong>: log in as you normally would, including any 2FA code or CAPTCHA,
        then click <em>“I’m logged in, save”</em>. We keep only the session cookies, not your password.
      </div>
      {message && <div className="notice error live-msg">{message}</div>}

      <div className="live-stage">
        <div
          ref={surface}
          className={`live-screen ${status}`}
          tabIndex={0}
          onMouseMove={onMouseMove}
          onMouseDown={onMouseButton('down')}
          onMouseUp={onMouseButton('up')}
          onContextMenu={(e) => e.preventDefault()}
          onKeyDown={onKey('down')}
          onKeyUp={onKey('up')}
          onPaste={onPaste}
        >
          <img ref={screen} alt="Live browser" draggable={false} width={VIEW_W} height={VIEW_H} />
          {status === 'starting' && <div className="live-overlay">Starting browser…</div>}
          {(status === 'closed' || status === 'error') && (
            <div className="live-overlay">
              <p>{status === 'closed' ? 'Browser closed' : 'Could not start the browser'}</p>
              <button className="btn primary" onClick={() => window.location.reload()}>
                Start again
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
