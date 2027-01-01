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
    park_required: '需 P 挡启动',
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
    park_required: 'wait',
    degraded: 'err',
    error: 'err',
    cleanup_pending: 'wait',
    unknown: 'idle'
  };
  const DESIRED_LABELS = {
    stopped: '用户已停止',
    running: '期望运行',
    awaiting_user: '等待首次启动'
  };
  const RADIO_LABELS = {
    on: '已开启',
    off: '已关闭',
    pending: '切换中',
    unknown: '未知'
  };
  const LOG_EMPTY = '该日志源尚不存在，或 AllPlay 还未运行。';

  let lastStatus = null;
  let lastConnectionError = '';
  let pendingAction = false;
  let statusLoading = false;
  let refreshTimer = 0;
  let toastTimer = 0;
  let confirmResolver = null;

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

  function closeConfirm(answer) {
    $('confirmModal').hidden = true;
    const resolver = confirmResolver;
    confirmResolver = null;
    if (resolver) resolver(Boolean(answer));
  }

  function askConfirm(title, text, confirmLabel) {
    if (confirmResolver) closeConfirm(false);
    setText('confirmTitle', title);
    setText('confirmText', text);
    setText('confirmOk', confirmLabel || '确认');
    $('confirmModal').hidden = false;
    $('confirmOk').focus();
    return new Promise((resolve) => { confirmResolver = resolve; });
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

  function renderStatus() {
    const state = lastStatus && lastStatus.state ? lastStatus.state : 'unknown';
    const active = Boolean(lastStatus && lastStatus.active);
    const pill = $('statusPill');
    pill.dataset.tone = STATE_TONES[state] || 'idle';
    setText('stateText', STATE_LABELS[state] || state);

    setText('appVersion', lastStatus && lastStatus.version ? 'v' + lastStatus.version : '—');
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
    setText('radioChip', '蓝牙 ' + radioLabel(radio.bluetooth) + ' · 热点 ' + radioLabel(radio.hotspot));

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

    $('startBtn').disabled = locked || !cleanable || ['running', 'starting', 'stopping'].includes(state);
    $('restartBtn').disabled = locked || !cleanable || !active;
    $('stopBtn').disabled = locked || !cleanable || ['stopped'].includes(state);
    for (const button of document.querySelectorAll('[data-radio]')) {
      button.disabled = locked || !active;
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
    const ok = await askConfirm(
      '启动 AllPlay',
      '请确认车辆处于 Ready + P 挡。启动前会在后台核对 P 挡和车速，检查未通过时不会执行。启动会调用上游 restart_media.sh，注册 runit 服务并重启 QtCar 界面；rootd 默认还会启用 OTA 任务拦截。',
      '确认启动'
    );
    if (ok) await performAction('start', '已发送启动请求，正在后台准备 AllPlay');
  }

  async function onRestart() {
    const ok = await askConfirm(
      '重启 AllPlay',
      '请确认车辆处于 Ready + P 挡。重启前会核对 P 挡和车速，检查未通过时当前实例保持运行。通过后会停止并重新启动 AllPlay、重启 QtCar 界面；无线 CarPlay 连接会短暂中断。',
      '确认重启'
    );
    if (ok) await performAction('restart', '已发送重启请求');
  }

  async function onStop() {
    const ok = await askConfirm(
      '停止 AllPlay',
      '请在车辆 Ready + P 挡下操作。停止会关闭 AllPlay 的蓝牙广播、热点与媒体进程，并请求恢复 AllPlay 默认的 OTA 任务拦截（可能重启 odin-engine）；部署文件会保留，随时可以再次启动。',
      '确认停止'
    );
    if (ok) await performAction('stop', '已发送停止请求');
  }

  async function onRadio(button) {
    const name = button.dataset.radio;
    const value = button.dataset.value;
    const label = name === 'bluetooth' ? '蓝牙广播' : 'Wi‑Fi 热点';
    await performAction('radio ' + name + ' ' + value, '已请求 ' + label + (value === 'on' ? '开启' : '关闭'));
    window.setTimeout(refreshStatus, 1200);
  }

  function bindEvents() {
    $('startBtn').addEventListener('click', onStart);
    $('restartBtn').addEventListener('click', onRestart);
    $('stopBtn').addEventListener('click', onStop);
    for (const button of document.querySelectorAll('[data-radio]')) {
      button.addEventListener('click', () => onRadio(button));
    }
    $('logsRefreshBtn').addEventListener('click', refreshLogs);
    $('logSelect').addEventListener('change', refreshLogs);
    $('confirmCancel').addEventListener('click', () => closeConfirm(false));
    $('confirmOk').addEventListener('click', () => closeConfirm(true));
    $('confirmModal').addEventListener('click', (event) => {
      if (event.target === $('confirmModal')) closeConfirm(false);
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && !$('confirmModal').hidden) closeConfirm(false);
    });
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && bridgeAvailable) {
        refreshStatus();
        refreshLogs();
      }
    });
  }

  bindEvents();
  renderButtons();
  if (bridgeAvailable) {
    refreshStatus();
    refreshLogs();
    scheduleRefresh(3500);
  } else {
    setText('stateText', '等待 PlaidBox 桥接');
  }
})();
