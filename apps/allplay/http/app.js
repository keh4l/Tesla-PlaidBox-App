'use strict';

(function () {
  const $ = (id) => document.getElementById(id);
  const bridge = window.TeslaAppStoreBridge;
  const bridgeAvailable = Boolean(bridge && typeof bridge.execHost === 'function');
  const STATE_LABELS = {
    running: '运行中',
    starting: '启动中',
    stopping: '停止中',
    stopped: '已停止',
    awaiting_user: '等待首次启动',
    degraded: '服务异常',
    error: '需要处理',
    cleanup_pending: '正在清理',
    unknown: '未知状态'
  };
  const STATE_TONES = {
    running: 'ok',
    starting: 'wait',
    stopping: 'wait',
    stopped: 'idle',
    awaiting_user: 'idle',
    degraded: 'err',
    error: 'err',
    cleanup_pending: 'wait',
    unknown: 'idle'
  };
  const STATE_COPY = {
    running: 'AllPlay 正在运行。在车机底栏点击 AllPlay 图标进入 CarPlay。',
    starting: '正在准备 AllPlay，稍候片刻…',
    stopping: '正在停止 AllPlay…',
    stopped: 'AllPlay 已停止。点击“启动 AllPlay”开始使用。',
    awaiting_user: '点击“启动 AllPlay”开始使用；首次安装不会自动启动。',
    degraded: '伴生服务状态异常，可尝试重启 AllPlay。',
    error: 'AllPlay 遇到问题，请查看下方运行日志。',
    cleanup_pending: '正在清理 AllPlay 运行文件…',
    unknown: '正在读取 AllPlay 状态…'
  };
  const DESIRED_LABELS = {
    stopped: '用户已停止',
    running: '期望运行',
    awaiting_user: '等待首次启动'
  };
  const RADIO_LABELS = {
    on: '已开启',
    off: '已关闭',
    pending: '切换中…',
    unknown: '未知'
  };
  const RADIO_NAMES = {
    bluetooth: { key: 'bluetooth', label: 'CarPlay 蓝牙', request: 'bluetooth' },
    hotspot: { key: 'hotspot', label: 'Wi‑Fi 热点', request: 'hotspot' },
    'va-block': { key: 'va_block', label: '屏蔽 OTA 更新', request: 'va-block' },
    'sim-share': { key: 'sim_share', label: '共享 SIM 流量', request: 'sim-share' }
  };
  const LOG_EMPTY = '该日志源尚不存在，或 AllPlay 还未运行。';

  let lastStatus = null;
  let lastConnectionError = '';
  let pendingAction = false;
  let statusLoading = false;
  let refreshTimer = 0;
  let toastTimer = 0;

  function setText(id, value) {
    const node = $(id);
    if (node) node.textContent = value == null ? '' : String(value);
  }

  function showToast(message, isError) {
    const node = $('toast');
    node.textContent = message;
    node.dataset.error = isError ? 'true' : 'false';
    node.hidden = false;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => { node.hidden = true; }, isError ? 6500 : 4200);
  }

  async function callHelper(args) {
    if (!bridgeAvailable) {
      return { ok: false, message: '未检测到 PlaidBox 宿主机桥接，请从应用内打开此页面。' };
    }
    try {
      const raw = await bridge.execHost('', args);
      let parsed = null;
      if (raw && typeof raw.stdout === 'string' && raw.stdout.trim()) {
        try { parsed = JSON.parse(raw.stdout); } catch (_) { parsed = null; }
      }
      if (parsed && typeof parsed === 'object') {
        if (!raw.ok && parsed.ok !== false) parsed.ok = false;
        return parsed;
      }
      return {
        ok: Boolean(raw && raw.ok),
        message: '控制脚本返回了非 JSON 输出',
        exit_code: raw && raw.exit_code
      };
    } catch (error) {
      return { ok: false, message: '桥接调用失败：' + (error && error.message ? error.message : String(error)) };
    }
  }

  function radioLabel(value) {
    return RADIO_LABELS[value] || value || RADIO_LABELS.unknown;
  }

  function radioState(name) {
    const radio = (lastStatus && lastStatus.radio) || {};
    const meta = RADIO_NAMES[name];
    const value = meta ? radio[meta.key] : 'unknown';
    return value || 'unknown';
  }

  function renderSwitch(name) {
    const meta = RADIO_NAMES[name];
    if (!meta) return;
    const value = radioState(name);
    const button = document.querySelector('[data-radio-toggle="' + name + '"]');
    if (!button) return;
    button.setAttribute('aria-checked', value === 'on' ? 'true' : 'false');
    button.dataset.pending = value === 'pending' ? 'true' : 'false';
  }

  function renderStatus() {
    const state = lastStatus && lastStatus.state ? lastStatus.state : 'unknown';
    const active = Boolean(lastStatus && lastStatus.active);
    const pill = $('statusPill');
    pill.dataset.tone = STATE_TONES[state] || 'idle';
    setText('stateText', STATE_LABELS[state] || state);
    setText('statusCopy', STATE_COPY[state] || STATE_COPY.unknown);
    setText('heroTitle', active ? 'AllPlay 正在运行' : 'AllPlay');

    setText('appVersion', lastStatus && lastStatus.version ? 'v' + lastStatus.version : '—');
    setText('versionChip', lastStatus && lastStatus.version ? 'v' + lastStatus.version : 'v—');
    setText('deployState', lastStatus && lastStatus.deployed ? '已解包' : '未解包');
    setText('svcState', lastStatus && lastStatus.service_running ? 'runit 运行中' : 'runit 未运行');
    setText('desiredChip', DESIRED_LABELS[lastStatus && lastStatus.desired] || '等待首次启动');
    $('firstRunBanner').hidden = !(lastStatus && lastStatus.state === 'awaiting_user');

    const showPids = lastStatus && active;
    const pids = (lastStatus && lastStatus.pids) || {};
    const pidValue = (value) => (showPids && Number(value) > 1 ? String(value) : '—');
    setText('pidRootd', pidValue(pids.rootd));
    setText('pidUsb', pidValue(pids.usb));
    setText('pidReceiver', pidValue(pids.receiver));
    setText('pidView', pidValue(pids.view));

    const radio = (lastStatus && lastStatus.radio) || {};
    setText('btState', radioLabel(radio.bluetooth));
    setText('hotspotState', radioLabel(radio.hotspot));
    setText('otaState', radioLabel(radio.va_block));
    setText('simState', radioLabel(radio.sim_share));
    setText('radioChip', '蓝牙 ' + radioLabel(radio.bluetooth) + ' · 热点 ' + radioLabel(radio.hotspot));
    $('mfiWarning').hidden = !(active && radio.mfi_missing === true);

    for (const name of Object.keys(RADIO_NAMES)) renderSwitch(name);

    const message = lastConnectionError || (lastStatus && lastStatus.last_error) || '';
    const banner = $('errorBanner');
    if (message) {
      banner.textContent = message;
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
    renderButtons();
  }

  function renderButtons() {
    const state = lastStatus && lastStatus.state ? lastStatus.state : 'unknown';
    const active = Boolean(lastStatus && lastStatus.active);
    const noBridge = !bridgeAvailable;
    const locked = noBridge || pendingAction || !lastStatus;
    const cleanable = !['cleanup_pending'].includes(state);
    const busy = ['starting', 'stopping'].includes(state);

    $('startBtn').disabled = locked || !cleanable || active || busy;
    $('startBtn').textContent = state === 'error' ? '重新启动 AllPlay' : '启动 AllPlay';
    $('restartBtn').disabled = locked || !cleanable || !active || busy;
    $('stopBtn').disabled = locked || !cleanable || busy || ['stopped'].includes(state);
    for (const button of document.querySelectorAll('[data-radio-toggle]')) {
      const name = button.dataset.radioToggle;
      const value = radioState(name);
      button.disabled = locked || !active || busy || value === 'pending' || value === 'unknown';
    }
    $('logsRefreshBtn').disabled = noBridge;
    $('logSelect').disabled = noBridge;
    $('bridgeBanner').hidden = bridgeAvailable;
  }

  async function refreshStatus() {
    if (!bridgeAvailable || statusLoading) return;
    statusLoading = true;
    try {
      const result = await callHelper('status');
      if (result && result.ok === true) {
        lastStatus = result;
        lastConnectionError = '';
      } else {
        lastConnectionError = (result && result.message) || '读取 AllPlay 状态失败';
      }
    } catch (error) {
      lastConnectionError = '读取 AllPlay 状态失败：' + (error && error.message ? error.message : String(error));
    } finally {
      statusLoading = false;
    }
    renderStatus();
  }

  async function refreshLogs() {
    if (!bridgeAvailable) return;
    const name = $('logSelect').value;
    const result = await callHelper('logs ' + name);
    const output = $('logOutput');
    if (!result || result.ok !== true) {
      output.textContent = (result && result.message) || '读取日志失败。';
      return;
    }
    if (!result.exists) {
      output.textContent = LOG_EMPTY;
      return;
    }
    output.textContent = result.content && result.content.length ? result.content : '（日志为空）';
  }

  function nextRefreshDelay() {
    const state = lastStatus && lastStatus.state;
    return ['starting', 'stopping', 'cleanup_pending'].includes(state) ? 1200 : 4000;
  }

  function scheduleRefresh(delay) {
    window.clearTimeout(refreshTimer);
    if (!bridgeAvailable) return;
    refreshTimer = window.setTimeout(async () => {
      await refreshStatus();
      scheduleRefresh(nextRefreshDelay());
    }, typeof delay === 'number' ? delay : nextRefreshDelay());
  }

  async function performAction(args, successText) {
    if (pendingAction || !bridgeAvailable) return;
    pendingAction = true;
    renderButtons();
    try {
      const result = await callHelper(args);
      if (result && result.ok === true) {
        showToast(successText || result.message || '操作已提交', false);
      } else {
        showToast((result && result.message) || '操作失败', true);
      }
    } finally {
      pendingAction = false;
      await refreshStatus();
      renderButtons();
      if (args === 'start' || args === 'restart' || args === 'stop') refreshLogs();
      scheduleRefresh(900);
    }
  }

  async function onStart() {
    await performAction('start', '已发送启动请求，正在准备 AllPlay');
  }

  async function onRestart() {
    await performAction('restart', '已发送重启请求');
  }

  async function onStop() {
    await performAction('stop', '已发送停止请求');
  }

  async function onRadioToggle(button) {
    const name = button.dataset.radioToggle;
    const meta = RADIO_NAMES[name];
    if (!meta) return;
    const current = radioState(name);
    const target = current === 'on' ? 'off' : 'on';
    await performAction('radio ' + meta.request + ' ' + target,
      '已请求' + meta.label + (target === 'on' ? '开启' : '关闭'));
    window.setTimeout(refreshStatus, 1200);
  }

  function bindEvents() {
    $('startBtn').addEventListener('click', onStart);
    $('restartBtn').addEventListener('click', onRestart);
    $('stopBtn').addEventListener('click', onStop);
    for (const button of document.querySelectorAll('[data-radio-toggle]')) {
      button.addEventListener('click', () => onRadioToggle(button));
    }
    $('logsRefreshBtn').addEventListener('click', refreshLogs);
    $('logSelect').addEventListener('change', refreshLogs);
    $('detailsPanel').addEventListener('toggle', () => {
      if ($('detailsPanel').open) refreshLogs();
    });
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && bridgeAvailable) {
        refreshStatus();
        if ($('detailsPanel').open) refreshLogs();
      }
    });
  }

  bindEvents();
  renderButtons();
  if (bridgeAvailable) {
    refreshStatus();
    scheduleRefresh(3500);
  } else {
    setText('stateText', '等待 PlaidBox 桥接');
    setText('statusCopy', '未检测到 PlaidBox 桥接，请从 PlaidBox 内打开此页面。');
  }
})();
