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

const headerEl = document.getElementById('settings-header')!;
const headerTitleEl = document.getElementById('header-title')!;
const headerSubEl = document.getElementById('header-subtitle')!;
const apiKeyEl = document.getElementById('api-key') as HTMLInputElement;
const keyBadgeEl = document.getElementById('key-badge')!;
const keyErrorEl = document.getElementById('key-error')!;
const toggleKeyVisBtn = document.getElementById('toggle-key-vis')!;
const eyeShow = document.getElementById('eye-show')!;
const eyeHide = document.getElementById('eye-hide')!;
const apiUrlEl = document.getElementById('api-url') as HTMLInputElement;
const modelEl = document.getElementById('model') as HTMLInputElement;
const thinkingEl = document.getElementById('thinking') as HTMLSelectElement;
const wlKeywordsEl = document.getElementById('wl-keywords') as HTMLInputElement;
const wlHotkeysEl = document.getElementById('wl-hotkeys') as HTMLInputElement;
const wlAppsEl = document.getElementById('wl-apps') as HTMLInputElement;
const wlWindowsEl = document.getElementById('wl-windows') as HTMLInputElement;
const autostartBtn = document.getElementById('autostart-toggle')!;
const logBtn = document.getElementById('log-toggle')!;
const saveBtn = document.getElementById('save-btn') as HTMLButtonElement;
const cancelBtn = document.getElementById('cancel-btn')!;
const closeBtn = document.getElementById('close-btn')!;
const footerNoteEl = document.getElementById('footer-note')!;
const presetBtns = Array.from(document.querySelectorAll<HTMLButtonElement>('.preset-pill'));
const modeBtns = Array.from(document.querySelectorAll<HTMLButtonElement>('.seg-btn'));

const PRESETS: Record<string, { url: string; model: string; thinking: string }> = {
  deepseek: {
    url: 'https://api.deepseek.com/v1/chat/completions',
    model: 'deepseek-flash',
    thinking: 'disabled',
  },
  openai: {
    url: 'https://api.openai.com/v1/chat/completions',
    model: 'gpt-4o',
    thinking: 'disabled',
  },
};

let isOnboarding = false;
let hasExistingKey = false;
let selectedMode = 'live';
let saving = false;

function setSwitch(el: HTMLElement, on: boolean) {
  el.classList.toggle('on', on);
  el.setAttribute('aria-checked', on ? 'true' : 'false');
}

function getSwitch(el: HTMLElement): boolean {
  return el.classList.contains('on');
}

function setMode(mode: string) {
  selectedMode = mode || 'live';
  modeBtns.forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.mode === selectedMode);
  });
}

function setActivePresetByUrl(url: string) {
  const lower = url.trim().toLowerCase();
  let key = 'custom';
  if (lower.includes('api.deepseek.com')) key = 'deepseek';
  else if (lower.includes('api.openai.com')) key = 'openai';
  presetBtns.forEach((btn) => btn.classList.toggle('active', btn.dataset.preset === key));
}

function showKeyError(msg: string) {
  if (!msg) {
    keyErrorEl.classList.add('hidden');
    apiKeyEl.classList.remove('invalid');
    return;
  }
  keyErrorEl.textContent = msg;
  keyErrorEl.classList.remove('hidden');
  apiKeyEl.classList.add('invalid');
  apiKeyEl.focus();
}

function parseCSV(v: string): string[] {
  return v
    .replaceAll('，', ',')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
}

function closeWindow() {
  void api('/api/action', { type: isOnboarding ? 'quit' : 'close_settings' });
}

headerEl.addEventListener('mousedown', (e) => {
  if (e.button === 0 && !(e.target as HTMLElement).closest('.no-drag')) {
    void api('/api/action', { type: 'drag_settings' });
  }
});

toggleKeyVisBtn.addEventListener('click', () => {
  const isPwd = apiKeyEl.type === 'password';
  apiKeyEl.type = isPwd ? 'text' : 'password';
  eyeShow.classList.toggle('hidden', isPwd);
  eyeHide.classList.toggle('hidden', !isPwd);
});

presetBtns.forEach((btn) => {
  btn.addEventListener('click', () => {
    const id = btn.dataset.preset ?? 'custom';
    presetBtns.forEach((b) => b.classList.toggle('active', b === btn));
    if (PRESETS[id]) {
      apiUrlEl.value = PRESETS[id].url;
      modelEl.value = PRESETS[id].model;
      thinkingEl.value = PRESETS[id].thinking;
    } else {
      apiUrlEl.focus();
    }
  });
});

apiUrlEl.addEventListener('input', () => setActivePresetByUrl(apiUrlEl.value));
apiKeyEl.addEventListener('input', () => showKeyError(''));

modeBtns.forEach((btn) => {
  btn.addEventListener('click', () => setMode(btn.dataset.mode ?? 'live'));
});

autostartBtn.addEventListener('click', () => setSwitch(autostartBtn, !getSwitch(autostartBtn)));
logBtn.addEventListener('click', () => setSwitch(logBtn, !getSwitch(logBtn)));

cancelBtn.addEventListener('click', closeWindow);
closeBtn.addEventListener('click', closeWindow);

async function handleSave() {
  if (saving) return;
  const key = apiKeyEl.value.trim();
  if (!key && !hasExistingKey) {
    showKeyError('请先填写 API Key');
    return;
  }
  saving = true;
  saveBtn.disabled = true;
  saveBtn.textContent = isOnboarding ? '正在启动...' : '正在保存...';
  showKeyError('');

  const payload = {
    api_key: key,
    input_mode: selectedMode,
    brain: {
      url: apiUrlEl.value.trim() || 'https://api.deepseek.com/v1/chat/completions',
      model: modelEl.value.trim() || 'deepseek-flash',
      thinking: thinkingEl.value || 'disabled',
    },
    logging: {
      enabled: getSwitch(logBtn),
    },
    autostart: getSwitch(autostartBtn),
    safety: {
      whitelist: {
        auto_approve_safe_open_app: true,
        keywords: parseCSV(wlKeywordsEl.value),
        hotkeys: parseCSV(wlHotkeysEl.value),
        apps: parseCSV(wlAppsEl.value),
        windows: parseCSV(wlWindowsEl.value),
      },
    },
  };

  try {
    const res = await api('/api/settings', payload);
    if (!res.ok) {
      const data = await res.json().catch(() => ({ error: '保存失败，请重试' }));
      showKeyError(String(data.error || '保存失败，请重试'));
      return;
    }
    if (!isOnboarding) {
      void api('/api/action', { type: 'close_settings' });
    }
  } catch {
    showKeyError('网络或本地服务异常，请重试');
  } finally {
    saving = false;
    saveBtn.disabled = false;
    saveBtn.textContent = isOnboarding ? '保存并启动灵动岛' : '保存设置';
  }
}

saveBtn.addEventListener('click', () => void handleSave());

apiKeyEl.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') {
    e.preventDefault();
    void handleSave();
  }
});

function applyModeUI() {
  if (isOnboarding) {
    headerTitleEl.textContent = '欢迎使用 DeskDive';
    headerSubEl.textContent = '填入 API Key 完成最小配置，保存后立即启动灵动岛';
    cancelBtn.textContent = '暂不配置并退出';
    saveBtn.textContent = '保存并启动灵动岛';
    footerNoteEl.textContent = '仅本地保存，不会上传你的密钥';
    window.setTimeout(() => apiKeyEl.focus(), 60);
  } else {
    headerTitleEl.textContent = '偏好设置';
    headerSubEl.textContent = '修改后实时生效 · 仅本地安全存储';
    cancelBtn.textContent = '取消';
    saveBtn.textContent = '保存设置';
    footerNoteEl.textContent = '仅本地保存 .env 与 config.yaml';
  }
  keyBadgeEl.textContent = hasExistingKey ? '已配置' : '必填';
  keyBadgeEl.classList.toggle('ok', hasExistingKey);
}

async function loadState() {
  const res = await api('/api/state');
  if (!res.ok) return;
  const st = await res.json();
  isOnboarding = Boolean(st.onboarding);
  hasExistingKey = Boolean(st.has_api_key);
  apiKeyEl.placeholder = hasExistingKey ? '已配置（留空保持原值）' : 'sk-...';
  const url = st.config?.brain?.url ?? 'https://api.deepseek.com/v1/chat/completions';
  apiUrlEl.value = url;
  setActivePresetByUrl(url);
  modelEl.value = st.config?.brain?.model ?? 'deepseek-flash';
  thinkingEl.value = st.config?.brain?.thinking ?? 'disabled';
  setMode(st.config?.input_mode ?? 'live');
  const wl = st.config?.safety?.whitelist ?? {};
  wlKeywordsEl.value = (wl.keywords ?? []).join(', ');
  wlHotkeysEl.value = (wl.hotkeys ?? []).join(', ');
  wlAppsEl.value = (wl.apps ?? []).join(', ');
  wlWindowsEl.value = (wl.windows ?? []).join(', ');
  setSwitch(autostartBtn, Boolean(st.autostart));
  setSwitch(logBtn, st.config?.logging?.enabled !== false);
  applyModeUI();
}

void loadState();
