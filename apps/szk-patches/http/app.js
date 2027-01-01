'use strict';

(function () {
  const $ = (id) => document.getElementById(id);
  const bridge = window.TeslaAppStoreBridge;
  const bridgeAvailable = Boolean(bridge && typeof bridge.execHost === 'function');
  let catalog = null;
  let lastStatus = null;
  let busy = false;
  let toastTimer = 0;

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
      return { ok: Boolean(raw && raw.ok), message: '控制脚本返回了非 JSON 输出', exit_code: raw && raw.exit_code };
    } catch (error) {
      return { ok: false, code: 'bridge_error', message: '桥接调用失败：' + (error && error.message ? error.message : String(error)) };
    }
  }

  function renderTags(feature) {
    const tags = [];
    if (feature.risk === 'high') tags.push('<span class="tag tag-risk">高风险</span>');
    else tags.push('<span class="tag tag-normal">常规</span>');
    tags.push('<span class="tag">' + escapeHtml(feature.region || '未分区') + '</span>');
    if (feature.requires_revalidation) tags.push('<span class="tag tag-warn">接入前需重验</span>');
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
    const disabled = !bridgeAvailable || !catalog;
    return `
      <article class="feature-card" data-risk="${escapeHtml(feature.risk || 'normal')}">
        <div class="feature-main">
          <div class="feature-top">
            <span class="id-chip">${escapeHtml(feature.id)}</span>
            ${renderTags(feature)}
          </div>
          <h3>${escapeHtml(feature.title)}</h3>
          <p class="feature-summary">${escapeHtml(feature.summary)}</p>
          <div class="feature-notes">${pre}${bad}${notes}</div>
        </div>
        <div class="feature-side">
          <span class="status-disabled">运行时禁用</span>
          <div class="feature-actions">
            <button class="btn btn-small btn-ghost" type="button" data-op="switch"
              data-feature-id="${escapeHtml(feature.id)}" aria-pressed="false"
              ${disabled ? 'disabled' : ''} title="调用 subswitch-toggle 接口">开关</button>
            <button class="btn btn-small btn-apply" type="button" data-op="apply"
              data-feature-id="${escapeHtml(feature.id)}"
              ${disabled ? 'disabled' : ''} title="调用 apply 接口">应用</button>
            <button class="btn btn-small btn-revert" type="button" data-op="revert"
              data-feature-id="${escapeHtml(feature.id)}"
              ${disabled ? 'disabled' : ''} title="调用 revert 接口">回滚</button>
          </div>
        </div>
      </article>`;
  }

  function renderFeatures() {
    const list = $('featureList');
    const features = catalog && Array.isArray(catalog.features) ? catalog.features : [];
    if (!features.length) {
      list.innerHTML = '<article class="loading-card">功能清单为空或无法读取。</article>';
      return;
    }
    list.innerHTML = features.map(renderFeature).join('');
  }

  async function loadCatalog() {
    try {
      const response = await fetch('./features.json', { cache: 'no-store' });
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const data = await response.json();
      if (!data || !Array.isArray(data.features)) throw new Error('features 数组缺失');
      catalog = data;
      const count = data.features.length;
      $('featureCount').textContent = String(count);
      $('catalogMeta').textContent = count + ' 个功能 · 0 个可启用 · 清单与 helper 接口骨架，不包含车机运行时';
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
    try {
      const result = await callHelper('status');
      lastStatus = result;
      setApiResult(result && result.code ? result.code : (result && result.ok ? 'runtime_disabled' : 'error'), result);
      if (!result || !result.ok) {
        showToast((result && result.message) || '状态查询失败', true);
        return;
      }
      const reason = result.reason || (catalog && catalog.reason) || '运行时未接入';
      $('runtimeBanner').innerHTML = '<b>安全状态：</b>' + escapeHtml(reason) +
        ' 所有应用、回滚和开关调用都会返回 <code>runtime_disabled</code>。';
      if (catalog) {
        const byId = new Map((result.features || []).map((item) => [item.id, item]));
        catalog.features = catalog.features.map((item) => Object.assign({}, item, byId.get(item.id) || {}));
        renderFeatures();
      }
      showToast('状态已刷新：' + result.feature_count + ' 个功能均未启用', false);
    } finally {
      busy = false;
    }
  }

  async function invokeFeature(button) {
    if (busy) return;
    const id = button.dataset.featureId;
    const op = button.dataset.op;
    if (!id || !op) return;
    let args = '';
    let title = '';
    if (op === 'switch') args = 'subswitch-toggle ' + id;
    else if (op === 'apply') args = 'apply ' + id;
    else if (op === 'revert') args = 'revert ' + id;
    else return;
    busy = true;
    setApiResult('调用 ' + args, { action: args });
    try {
      const result = await callHelper(args);
      title = result && result.code ? result.code : (result && result.ok ? 'ok' : 'error');
      setApiResult(title, result);
      if (result && result.code === 'runtime_disabled') {
        showToast(result.message || '本地骨架：运行时未接入。', false);
      } else if (result && result.ok) {
        showToast(result.message || '操作完成', false);
      } else {
        showToast((result && result.message) || '接口调用失败', true);
      }
    } finally {
      busy = false;
    }
  }

  function bindEvents() {
    $('refreshBtn').addEventListener('click', refreshStatus);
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
  });
})();
