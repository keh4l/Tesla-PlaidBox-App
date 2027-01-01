'use strict';

(function () {
  const $ = (id) => document.getElementById(id);
  const bridge = window.TeslaAppStoreBridge;
  const bridgeAvailable = Boolean(bridge && typeof bridge.execHost === 'function');
  let catalog = null;
  let lastStatus = null;
  let busy = false;
  let toastTimer = 0;
  let pollTimer = 0;
  let notifiedJobId = '';

  const STATE_LABELS = {
    on: '已启用',
    off: '未启用',
    partial: '部分生效',
    staged: '已写入未挂载',
    unknown: '状态未知'
  };

  function escapeHtml(value) {
    return String(value == null ? '' : value)
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;')
      .replaceAll('"', '&quot;')
      .replaceAll("'", '&#39;');
  }

  function showToast(message, isError) {
    const node = $('toast');
    node.textContent = message;
    node.dataset.error = isError ? 'true' : 'false';
    node.hidden = false;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => { node.hidden = true; }, isError ? 6500 : 4200);
  }

  function setApiResult(title, payload) {
    $('apiState').textContent = title;
    $('apiOutput').textContent = JSON.stringify(payload, null, 2);
  }

  async function callHelper(args) {
    if (!bridgeAvailable) {
      return { ok: false, code: 'no_bridge', message: '未检测到 PlaidBox 宿主机桥接，请从应用内打开此页面。' };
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
      return { ok: Boolean(raw && raw.ok), code: 'invalid_response', message: '控制脚本返回了非 JSON 输出', exit_code: raw && raw.exit_code };
    } catch (error) {
      return { ok: false, code: 'bridge_error', message: '桥接调用失败：' + (error && error.message ? error.message : String(error)) };
    }
  }

  function runtimeReady() {
    return bridgeAvailable && lastStatus && lastStatus.ok && lastStatus.runtime_enabled;
  }

  function jobActive(result) {
    return Boolean(result && result.job && (result.job.state === 'queued' || result.job.state === 'running'));
  }

  function schedulePoll(active) {
    window.clearTimeout(pollTimer);
    pollTimer = 0;
    if (active) {
      pollTimer = window.setTimeout(() => {
        pollTimer = 0;
        if (!busy) refreshStatus();
      }, 1500);
    }
  }

  function maybeNotifyJob(result) {
    const job = result && result.job;
    if (!job || !job.id || job.id === notifiedJobId) return;
    if (job.state === 'succeeded' || job.state === 'failed' || job.state === 'canceled_by_uninstall') {
      notifiedJobId = job.id;
      showToast(job.message || (job.state === 'succeeded' ? '操作完成' : '操作未完成'), job.state === 'failed');
    }
  }

  function renderTags(feature) {
    const tags = [];
    if (feature.risk === 'high') tags.push('<span class="tag tag-risk">高风险</span>');
    else tags.push('<span class="tag tag-normal">常规</span>');
    tags.push('<span class="tag">' + escapeHtml(feature.region || '未分区') + '</span>');
    if (feature.requires_revalidation) tags.push('<span class="tag tag-warn">实车需重验</span>');
    if (feature.recorded_enabled && feature.runtime_state !== 'on') tags.push('<span class="tag tag-warn">记录已启用 · 待恢复</span>');
    if (feature.managed_by) tags.push('<span class="tag tag-warn">由 ' + escapeHtml(feature.managed_by) + ' 管理</span>');
    return tags.join('');
  }

  function renderFeature(feature) {
    const preconditions = Array.isArray(feature.preconditions) ? feature.preconditions : [];
    const conflicts = Array.isArray(feature.conflicts) ? feature.conflicts : [];
    const notes = feature.notes ? '<span><b>备注：</b>' + escapeHtml(feature.notes) + '</span>' : '';
    const pre = preconditions.length
      ? '<span><b>前置：</b>' + escapeHtml(preconditions.join('；')) + '</span>'
      : '';
    const bad = conflicts.length
      ? '<span><b>冲突：</b>' + escapeHtml(conflicts.join('、')) + '</span>'
      : '';
    const state = feature.runtime_state || 'unknown';
    const statusLabel = STATE_LABELS[state] || STATE_LABELS.unknown;
    const ready = runtimeReady() && !jobActive(lastStatus);
    const canApply = Boolean(ready && feature.can_apply);
    const canRevert = Boolean(ready && feature.can_revert);
    const canSwitch = canApply || canRevert;
    const detail = [];
    if (feature.state_error) detail.push('<span><b>状态错误：</b>' + escapeHtml(feature.state_error) + '</span>');
    if (!canApply && feature.apply_block_reason) detail.push('<span><b>应用限制：</b>' + escapeHtml(feature.apply_block_reason) + '</span>');
    if (!canRevert && feature.revert_block_reason) detail.push('<span><b>回滚限制：</b>' + escapeHtml(feature.revert_block_reason) + '</span>');
    if (Array.isArray(feature.revert_effects) && feature.revert_effects.length) {
      detail.push('<span><b>回滚联动：</b>' + escapeHtml(feature.revert_effects.join('、')) + '</span>');
    }
    (feature.warnings || []).forEach((warning) => {
      detail.push('<span><b>提示：</b>' + escapeHtml(warning) + '</span>');
    });
    const switchTitle = canSwitch
      ? (state === 'on' ? '实际回滚该功能' : '实际应用该功能')
      : ((feature.apply_block_reason || feature.revert_block_reason) || '当前不允许操作');
    const applyTitle = canApply ? '调用实际 apply 接口' : (feature.apply_block_reason || '当前不允许应用');
    const revertTitle = canRevert ? '调用实际 revert 接口' : (feature.revert_block_reason || '当前不允许回滚');
    return `
      <article class="feature-card" data-risk="${escapeHtml(feature.risk || 'normal')}" data-state="${escapeHtml(state)}">
        <div class="feature-main">
          <div class="feature-top">
            <span class="id-chip">${escapeHtml(feature.id)}</span>
            ${renderTags(feature)}
          </div>
          <h3>${escapeHtml(feature.title)}</h3>
          <p class="feature-summary">${escapeHtml(feature.summary)}</p>
          <div class="feature-notes">${pre}${bad}${notes}${detail.join('')}</div>
        </div>
        <div class="feature-side">
          <span class="status-pill status-${escapeHtml(state)}">${escapeHtml(statusLabel)}</span>
          <div class="feature-actions">
            <button class="btn btn-small btn-ghost" type="button" data-op="switch"
              data-feature-id="${escapeHtml(feature.id)}" aria-pressed="${feature.enabled ? 'true' : 'false'}"
              ${canSwitch ? '' : 'disabled'} title="${escapeHtml(switchTitle)}">开关</button>
            <button class="btn btn-small btn-apply" type="button" data-op="apply"
              data-feature-id="${escapeHtml(feature.id)}"
              ${canApply ? '' : 'disabled'} title="${escapeHtml(applyTitle)}">应用</button>
            <button class="btn btn-small btn-revert" type="button" data-op="revert"
              data-feature-id="${escapeHtml(feature.id)}"
              ${canRevert ? '' : 'disabled'} title="${escapeHtml(revertTitle)}">回滚</button>
          </div>
        </div>
      </article>`;
  }

  function renderFeatures() {
    const list = $('featureList');
    const features = catalog && Array.isArray(catalog.features) ? catalog.features : [];
    if (!features.length) {
      list.innerHTML = '<article class="loading-card">功能清单为空或读取失败。</article>';
      return;
    }
    list.innerHTML = features.map(renderFeature).join('');
  }

  function updateHero(result) {
    const observed = Boolean(result.vehicle_state_observed);
    $('featureCount').textContent = String(result.feature_count || 0);
    $('buildProfile').textContent = result.build_profile || '未知';
    $('runtimeMode').textContent = result.runtime_enabled ? (observed ? '本地 root' : '本地 · 未观测') : '不可用';
    $('autoRestoreState').textContent = result.auto_restore_enabled ? '开启' : '关闭';
    const gate = result.parking_gate || {};
    $('parkingGateState').textContent = gate.ok ? 'P · 零速' : (gate.code === 'park_required' ? '已阻止' : '未知');
    $('parkingGateState').title = gate.reason || '';
    $('eapGuardState').textContent = result.eap_guard_present ? '已确认' : '未确认';
    if (result.uninstall_pending) {
      $('topRuntime').textContent = '卸载处理中 · 禁止新操作';
    } else {
      $('topRuntime').textContent = result.runtime_enabled ? '本地 root · 自动恢复关闭' : '本地运行时不可用';
    }
  }

  function updateCatalogMeta(result) {
    if (!catalog) return;
    const enabled = (result.features || []).filter((item) => item.enabled).length;
    const pending = (result.pending_restore || []).length;
    $('catalogMeta').textContent = String(result.feature_count || 0) + ' 个功能 · ' +
      enabled + ' 个当前生效 · ' + pending + ' 个记录待恢复 (auto restore off)';
  }

  function updateRuntimeBanner(result) {
    const parts = [];
    parts.push('<b>本地运行时：</b>' + escapeHtml(result.runtime_reason || '车机本地 root 执行') + '。');
    if (result.status_duration_ms != null) {
      parts.push(' 状态测量：<code>' + escapeHtml(String(result.status_duration_ms)) + ' ms</code> / ' +
        escapeHtml(String((result.status_timing && result.status_timing.bridge_budget_ms) || 12000)) + ' ms 桥接预算。');
    }
    if (result.parking_gate && result.parking_gate.ok !== true) {
      parts.push('<br><b>硬门控：</b>' + escapeHtml(result.parking_gate.reason || '需 P 挡且车速为 0') + '。');
    }
    if (result.uninstall_pending) {
      parts.push('<br><b>卸载处理中：</b>' + escapeHtml(result.uninstall_state || 'active_job_preserved') +
        '；DATA_DIR 保留，worker 到安全边界后退出，禁止启动新 job。');
    }
    if (result.job) {
      const job = result.job;
      parts.push(' 当前任务：<code>' + escapeHtml(String(job.action || '')) +
        (job.feature_id ? ' ' + escapeHtml(job.feature_id) : '') + '</code> · ' +
        escapeHtml(String(job.state || '')) + '。');
      if (job.message) parts.push(' ' + escapeHtml(job.message) + '。');
    }
    if (Array.isArray(result.pending_restore) && result.pending_restore.length) {
      parts.push(' 重启后待恢复：<code>' + escapeHtml(result.pending_restore.join(', ')) + '</code>。');
    }
    if (result.recovery && Array.isArray(result.recovery.manual_restore_candidates) && result.recovery.manual_restore_candidates.length) {
      parts.push(' 可手动确认恢复 B/C 区：<code>' + escapeHtml(result.recovery.manual_restore_candidates.join(', ')) + '</code>。');
    }
    if (Array.isArray(result.warnings) && result.warnings.length) {
      parts.push('<br><b>提示：</b>' + escapeHtml(result.warnings.join('；')));
    }
    $('runtimeBanner').innerHTML = parts.join('');
    const errors = Array.isArray(result.errors) ? result.errors : [];
    if (errors.length) {
      $('runtimeBanner').classList.add('banner-warn');
    } else {
      $('runtimeBanner').classList.remove('banner-warn');
    }
  }

  async function loadCatalog() {
    try {
      const response = await fetch('./features.json', { cache: 'no-store' });
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const data = await response.json();
      if (!data || !Array.isArray(data.features)) throw new Error('features 数组缺失');
      catalog = data;
      $('featureCount').textContent = String(data.features.length);
      $('catalogMeta').textContent = data.features.length + ' 个功能 · 运行时状态待查询';
      $('restoreBtn').disabled = true;
      renderFeatures();
    } catch (error) {
      catalog = null;
      $('featureList').innerHTML = '<article class="loading-card">读取 features.json 失败：' + escapeHtml(error.message || String(error)) + '</article>';
      $('catalogMeta').textContent = '本地清单读取失败';
    }
    $('bridgeBanner').hidden = bridgeAvailable;
  }

  async function refreshStatus() {
    if (!bridgeAvailable) {
      showToast('未检测到 PlaidBox 桥接，无法调用状态接口。', true);
      return;
    }
    if (busy) return;
    busy = true;
    setApiResult('查询中…', { action: 'status' });
    let scheduleActive = false;
    let preparing = false;
    try {
      const result = await callHelper('status');
      lastStatus = result;
      if (result && result.code === 'runtime_preparing') {
        preparing = true;
        $('runtimeBanner').innerHTML = '<b>本地运行时：</b>' + escapeHtml(result.message || '正在准备运行时，请稍后重试');
        $('runtimeBanner').classList.remove('banner-warn');
        $('errorBanner').hidden = true;
        $('topRuntime').textContent = '正在准备本地运行时';
        $('restoreBtn').disabled = true;
        if (catalog) renderFeatures();
        setApiResult('runtime_preparing', result);
        scheduleActive = true;
        return;
      }
      if (!result || !result.ok) {
        const message = (result && result.message) || '状态查询失败';
        setApiResult((result && result.code) || 'error', result || {});
        $('runtimeBanner').innerHTML = '<b>本地运行时：</b>' + escapeHtml(message);
        $('runtimeBanner').classList.add('banner-warn');
        $('topRuntime').textContent = '本地运行时不可用';
        $('errorBanner').textContent = message;
        $('errorBanner').hidden = false;
        if (catalog) renderFeatures();
        $('restoreBtn').disabled = true;
        showToast(message, true);
        return;
      }
      $('errorBanner').hidden = true;
      updateHero(result);
      updateRuntimeBanner(result);
      updateCatalogMeta(result);
      if (catalog) {
        const byId = new Map((result.features || []).map((item) => [item.id, item]));
        catalog.features = catalog.features.map((item) => Object.assign({}, item, byId.get(item.id) || {}));
        renderFeatures();
      }
      const candidates = result.recovery && Array.isArray(result.recovery.manual_restore_candidates)
        ? result.recovery.manual_restore_candidates : [];
      const active = jobActive(result);
      const gateOk = Boolean(result.parking_gate && result.parking_gate.ok === true);
      $('restoreBtn').disabled = !(runtimeReady() && !active && !result.uninstall_pending && gateOk && candidates.length > 0);
      $('restoreBtn').textContent = candidates.length
        ? '恢复 B/C 区（需确认）· ' + candidates.length : '恢复 B/C 区（需确认）';
      setApiResult(active ? 'job:' + result.job.state : 'status', result);
      maybeNotifyJob(result);
      scheduleActive = active;
    } finally {
      busy = false;
      schedulePoll(scheduleActive || preparing);
    }
  }

  function findFeature(id) {
    return catalog && Array.isArray(catalog.features)
      ? catalog.features.find((item) => item.id === id) : null;
  }

  async function refreshAfterAction() {
    if (!busy) await refreshStatus();
  }

  async function invokeFeature(button) {
    if (busy) return;
    const id = button.dataset.featureId;
    const op = button.dataset.op;
    if (!id || !op) return;
    const feature = findFeature(id);
    let args = '';
    if (op === 'switch') args = 'subswitch-toggle ' + id;
    else if (op === 'apply') args = 'apply ' + id;
    else if (op === 'revert') args = 'revert ' + id;
    else return;
    const forward = op === 'apply' || (op === 'switch' && (!feature || feature.runtime_state !== 'on'));
    const title = feature && feature.title ? feature.title : id;
    let confirmText = '确认' + (forward ? '应用' : '回滚') + '「' + title + '」（' + id + '）？\n' +
      '该操作会调用车机本地 SZK 引擎并可能重启 QtCar 相关服务。\n' +
      '后端会通过 /usr/local/bin/lv 强制检查 P 挡和车速 0；读取失败或不在 P 挡/零速时直接拒绝。\n' +
      '请在车辆 Ready + P 挡并确认风险后继续。';
    if (!forward && feature && Array.isArray(feature.revert_effects) && feature.revert_effects.length) {
      confirmText += '\n将联动回滚：' + feature.revert_effects.join('、');
    }
    if (!window.confirm(confirmText)) return;
    busy = true;
    setApiResult('调用 ' + args, { action: args });
    let shouldRefresh = false;
    try {
      const result = await callHelper(args);
      setApiResult((result && result.code) || (result && result.ok ? 'ok' : 'error'), result);
      if (result && result.ok && (result.accepted || result.job_id)) {
        showToast(result.message || '操作已排队', false);
      } else if (result && result.ok) {
        showToast(result.message || '操作完成', false);
      } else {
        showToast((result && result.message) || '接口调用失败', true);
      }
      shouldRefresh = true;
    } finally {
      busy = false;
    }
    if (shouldRefresh) await refreshAfterAction();
  }

  async function restoreRecorded() {
    if (busy) return;
    const candidates = lastStatus && lastStatus.recovery ? lastStatus.recovery.manual_restore_candidates || [] : [];
    if (!candidates.length) { showToast('没有可手动恢复的 B/C 区记录。', false); return; }
    const ok = window.confirm(
      '确认手动恢复已记录的 B/C 区功能（' + candidates.join(', ') + '）？\n' +
      '只恢复 manual_restore_safe 功能；EAP 与 A 区 (mcu/live/webcam_full/noflash) 不会恢复。\n' +
      '后端会强制检查 P 挡和车速 0；读取失败或不在 P 挡/零速时直接拒绝。\n' +
      '该操作会实际应用补丁并重启相关 QtCar 服务，请在车辆 Ready + P 挡并确认现场风险后继续。'
    );
    if (!ok) return;
    busy = true;
    setApiResult('调用 restore confirm', { action: 'restore confirm' });
    let shouldRefresh = false;
    try {
      const result = await callHelper('restore confirm');
      setApiResult((result && result.code) || (result && result.ok ? 'ok' : 'error'), result);
      if (result && result.ok && (result.accepted || result.job_id)) {
        showToast(result.message || '恢复任务已排队', false);
      } else {
        showToast((result && result.message) || (result && result.ok ? '恢复完成' : '恢复未完成'), !(result && result.ok));
      }
      shouldRefresh = true;
    } finally {
      busy = false;
    }
    if (shouldRefresh) await refreshAfterAction();
  }

  function bindEvents() {
    $('refreshBtn').addEventListener('click', refreshStatus);
    $('restoreBtn').addEventListener('click', restoreRecorded);
    $('restoreBtn').disabled = true;
    $('featureList').addEventListener('click', (event) => {
      const button = event.target.closest('button[data-op]');
      if (!button || button.disabled) return;
      invokeFeature(button);
    });
    $('refreshBtn').disabled = !bridgeAvailable;
  }

  bindEvents();
  loadCatalog().then(() => {
    $('refreshBtn').disabled = !bridgeAvailable;
    if (bridgeAvailable) refreshStatus();
    else $('topRuntime').textContent = '未检测到桥接';
  });
})();
