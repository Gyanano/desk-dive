const params = new URLSearchParams(window.location.search);
const token = params.get('token') ?? '';

function api(path: string, body?: unknown): Promise<Response> {
  return fetch(path, {
    method: body !== undefined ? 'POST' : 'GET',
    headers: {
      'Content-Type': 'application/json',
      'X-DeskDive-Token': token,
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
}

const rootEl = document.getElementById('island-root')!;
const pillEl = document.getElementById('pill')!;
const micBtn = document.getElementById('mic-btn')!;
const micOn = document.getElementById('mic-icon-on')!;
const micOff = document.getElementById('mic-icon-off')!;
const liveCore = document.getElementById('live-core')!;
const waveEl = document.getElementById('wave')!;
const waveBars = Array.from(waveEl.querySelectorAll('span'));
const statusText = document.getElementById('status-text')!;
const promptForm = document.getElementById('prompt-form') as HTMLFormElement;
const promptInput = document.getElementById('prompt-input') as HTMLInputElement;
const confirmBtn = document.getElementById('confirm-btn')!;
const stopBtn = document.getElementById('stop-btn')!;
const drawBtn = document.getElementById('draw-btn')!;
const settingsBtn = document.getElementById('settings-btn')!;

let listening = true;
let composing = false;
let agentState = 'IDLE';
let lastW = 0;
let lastH = 0;

const STATE_LABELS: Record<string, string> = {
  LOADING: '加载中',
  IDLE: '就绪',
  LISTENING: '聆听中',
  THINKING: '思考中',
  ACTING: '执行中',
  PAUSED: '待确认',
};

function syncSize() {
  const rect = pillEl.getBoundingClientRect();
  const w = Math.max(listening ? 268 : 412, Math.ceil(rect.width) + 20);
  const h = 58;
  if (Math.abs(w - lastW) > 2 || Math.abs(h - lastH) > 2) {
    lastW = w;
    lastH = h;
    void api('/api/action', { type: 'resize_island', w, h });
  }
}

function setListening(active: boolean) {
  listening = active;
  micBtn.classList.toggle('active', active);
  micOn.classList.toggle('hidden', !active);
  micOff.classList.toggle('hidden', active);
  pillEl.classList.toggle('muted', !active);
  liveCore.classList.toggle('hidden', !active);
  promptForm.classList.toggle('hidden', active);
  waveEl.classList.toggle('active', active);
  if (!active) {
    updateWave(0);
  }
  syncSize();
}

function setState(state: string) {
  agentState = state;
  statusText.textContent = STATE_LABELS[state] ?? state;
  const busy = state === 'THINKING' || state === 'ACTING';
  const paused = state === 'PAUSED';
  stopBtn.classList.toggle('hidden', !busy && !paused);
  confirmBtn.classList.toggle('hidden', !paused);
  syncSize();
}

function updateWave(level: number) {
  const clamped = Math.max(0, Math.min(1, level));
  const weights = [0.55, 0.9, 1.0, 0.85, 0.5];
  waveBars.forEach((bar, idx) => {
    const px = 4 + Math.round(clamped * 14 * weights[idx]);
    bar.style.height = `${px}px`;
  });
}

micBtn.addEventListener('click', () => {
  void api('/api/action', { type: 'toggle_mic' });
});
drawBtn.addEventListener('click', () => {
  void api('/api/action', { type: 'toggle_draw' });
});
settingsBtn.addEventListener('click', () => {
  void api('/api/action', { type: 'open_settings' });
});
stopBtn.addEventListener('click', () => {
  void api('/api/action', { type: 'cancel' });
});
confirmBtn.addEventListener('click', () => {
  void api('/api/action', { type: 'confirm' });
});

liveCore.addEventListener('mousedown', (e) => {
  if (e.button === 0) {
    void api('/api/action', { type: 'drag_start' });
  }
});

promptInput.addEventListener('mousedown', () => {
  void api('/api/action', { type: 'focus_input', focus: true });
});
promptInput.addEventListener('focus', () => {
  void api('/api/action', { type: 'focus_input', focus: true });
});
promptInput.addEventListener('compositionstart', () => {
  composing = true;
});
promptInput.addEventListener('compositionend', () => {
  composing = false;
});
promptInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && (composing || e.isComposing || e.keyCode === 229)) {
    // Let Chinese IME commit its candidate word instead of submitting prematurely.
    e.stopPropagation();
  }
});
promptForm.addEventListener('submit', (e) => {
  e.preventDefault();
  if (composing) return;
  const txt = promptInput.value.trim();
  if (!txt) return;
  promptInput.value = '';
  void api('/api/action', { type: 'submit_text', text: txt });
});

async function bootstrap() {
  try {
    const res = await api('/api/state');
    if (res.ok) {
      const st = await res.json();
      setListening(Boolean(st.listening));
      setState(String(st.state || 'IDLE'));
    }
  } catch {
    // ignore
  }
  const es = new EventSource(`/api/events?token=${encodeURIComponent(token)}`);
  es.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      switch (msg.type) {
        case 'state':
          setState(String(msg.state || 'IDLE'));
          break;
        case 'listening':
          setListening(Boolean(msg.active));
          break;
        case 'level':
          if (!listening) return;
          updateWave(Number(msg.level) || 0);
          break;
        case 'transcript':
        case 'notice':
        case 'reply':
          // Rendered on the click-through Direct2D overlay so the pill never blocks mouse input.
          break;
        case 'drawing':
          drawBtn.classList.toggle('active', Boolean(msg.active));
          break;
        case 'focus_prompt':
          if (listening) setListening(false);
          window.setTimeout(() => promptInput.focus(), 40);
          break;
      }
    } catch {
      // ignore malformed event
    }
  };
  new ResizeObserver(() => syncSize()).observe(rootEl);
  syncSize();
}

void bootstrap();
