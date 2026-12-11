/* ==========================================================================
   旅小行 · 前端逻辑（原生 JS，无框架、无构建、可离线）
   ========================================================================== */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  toolbox: null,
  tasks: [],
  currentId: null,
  task: null,          // 当前任务完整数据
  steps: [],
  stats: {},
  es: null,
  tab: 'timeline',
  filter: 'all',
  running: false,
  agentMsg: null,      // 当前会话里最新的 agent 消息节点
  drawerTab: 'tools',  // tools | mcp
  mcpServers: [],
};

const KIND_LABEL = {
  queue: '入队', parse: '解析', plan: '规划', mcp: 'MCP',
  llm_call: '模型', decision: '决策', tool_call: '调用', tool_result: '返回',
  tool_error: '失败', guard: '护栏', planner: '补齐', summary: '总结',
  compose: '组装', final: '完成', error: '异常',
};

const KIND_CLASS = {
  llm_call: 'llm', decision: 'llm', summary: 'llm',
  tool_call: 'tool', tool_result: 'tool',
  mcp: 'mcp',
  guard: 'warn', tool_error: 'warn',
  error: 'error',
  final: 'final',
};

const KIND_GROUP = {
  llm_call: 'llm', decision: 'llm', summary: 'llm',
  tool_call: 'tool', tool_result: 'tool',
  mcp: 'mcp',
  guard: 'warn', tool_error: 'warn', error: 'warn',
};

/* ---------------- 基础工具 ---------------- */
function esc(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function money(n) {
  const v = Number(n || 0);
  return '¥' + v.toLocaleString('zh-CN');
}

function fmtDate(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const p = (x) => String(x).padStart(2, '0');
  return `${d.getMonth() + 1}/${d.getDate()} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function toast(message, type = '') {
  const el = $('#toast');
  el.textContent = message;
  el.className = 'toast show ' + type;
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => { el.className = 'toast ' + type; }, 2600);
}

async function api(path, options = {}) {
  const resp = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!resp.ok) {
    let detail = resp.statusText;
    try { detail = (await resp.json()).detail || detail; } catch (_) {}
    throw new Error(detail);
  }
  if (resp.status === 204) return null;
  return resp.json();
}

/* ---------------- 初始化 ---------------- */
async function init() {
  bindEvents();
  showWelcome();
  if (window.innerWidth <= 1040) {
    $('#shell').classList.add('trace-hidden');
    $('#traceToggle').textContent = '显示轨迹';
  }
  await Promise.all([loadToolbox(), loadTasks()]);
  const match = location.hash.match(/^#\/task\/([\w-]+)$/);
  if (match) selectTask(match[1]);
  const panel = location.hash.match(/^#\/(tools|mcp)$/);
  if (panel) { state.drawerTab = panel[1]; openDrawer(); }
}

function bindEvents() {
  $('#composer').addEventListener('submit', (e) => {
    e.preventDefault();
    const text = $('#input').value.trim();
    if (!text) return;
    if (state.running) { toast('上一个任务还在执行，请稍候', 'error'); return; }
    sendMessage(text);
  });

  const input = $('#input');
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      $('#composer').requestSubmit();
    }
  });
  input.addEventListener('input', () => {
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight, 180) + 'px';
  });

  $('#refreshTasks').addEventListener('click', () => { loadTasks(); toast('任务列表已刷新'); });
  $('#newSessionBtn').addEventListener('click', newSession);
  $('#toolsBtn').addEventListener('click', openDrawer);
  $('#closeDrawer').addEventListener('click', closeDrawer);
  $('#drawerMask').addEventListener('click', closeDrawer);

  $('#drawerTabs').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-tab]');
    if (!btn) return;
    state.drawerTab = btn.dataset.tab;
    renderDrawer();
  });

  const drawerBody = $('#drawerBody');
  drawerBody.addEventListener('click', onDrawerClick);
  drawerBody.addEventListener('submit', onDrawerSubmit);
  drawerBody.addEventListener('change', onDrawerChange);

  $('#traceToggle').addEventListener('click', () => {
    const shell = $('#shell');
    shell.classList.toggle('trace-hidden');
    const hidden = shell.classList.contains('trace-hidden');
    $('#traceToggle').textContent = hidden ? '显示轨迹' : '隐藏轨迹';
  });

  $('#traceTabs').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-tab]');
    if (!btn) return;
    state.tab = btn.dataset.tab;
    $$('#traceTabs button').forEach((b) => b.classList.toggle('active', b === btn));
    renderTrace();
  });

  $('#traceFilter').addEventListener('click', (e) => {
    if (e.target.id === 'downloadTrace') { downloadTrace(); return; }
    const btn = e.target.closest('button[data-filter]');
    if (!btn) return;
    state.filter = btn.dataset.filter;
    $$('#traceFilter button[data-filter]').forEach((b) => b.classList.toggle('active', b === btn));
    renderTrace();
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeDrawer();
  });
}

/* ---------------- 工具箱 ---------------- */
async function loadToolbox() {
  let data;
  try {
    data = await api('/api/toolbox');
  } catch (err) {
    $('#modelPill').className = 'pill warn';
    $('#modelPill').innerHTML = '<i class="dot"></i>后端未就绪';
    return;
  }
  state.toolbox = data;

  try {
    const mcpData = await api('/api/mcp/servers');
    state.mcpServers = mcpData.servers || [];
  } catch (_) {
    state.mcpServers = data.mcp?.servers || [];
  }

  const { model } = data;

  const mPill = $('#modelPill');
  if (model.ok) {
    mPill.className = 'pill ok';
    mPill.innerHTML = `<i class="dot"></i>${esc(model.name)} · 本地`;
    mPill.title = `Ollama: ${model.models.join(', ')}`;
  } else {
    mPill.className = 'pill warn';
    mPill.innerHTML = '<i class="dot"></i>模型离线 · 用规则规划器';
    mPill.title = model.error || '';
  }

  const enabled = state.mcpServers.filter((s) => s.enabled);
  const ready = enabled.filter((s) => s.status === 'ready');
  const toolCount = ready.reduce((n, s) => n + (s.tools?.length || s.tool_count || 0), 0);
  const allReady = enabled.length > 0 && ready.length === enabled.length;
  const mc = $('#mcpPill');
  mc.className = 'pill ' + (allReady ? 'ok' : 'warn');
  mc.innerHTML = `<i class="dot"></i>MCP ${ready.length}/${enabled.length} · ${toolCount} 工具`;
  mc.title = '点击「工具与 MCP」查看或修改 MCP 配置';

  renderExamples(data.examples || []);
  renderDrawer();
}

function renderExamples(examples) {
  const box = $('#examples');
  box.innerHTML = examples.slice(0, 3).map((ex) =>
    `<button type="button" class="example" data-q="${esc(ex)}">${esc(ex)}</button>`).join('');
  $$('.example', box).forEach((btn) => {
    btn.addEventListener('click', () => {
      const input = $('#input');
      input.value = btn.dataset.q;
      input.dispatchEvent(new Event('input'));
      input.focus();
    });
  });
}

function openDrawer() {
  $('#drawer').classList.add('open');
  $('#drawerMask').classList.add('open');
  renderDrawer();
}
function closeDrawer() {
  $('#drawer').classList.remove('open');
  $('#drawerMask').classList.remove('open');
}

function mcpStatusText(server) {
  if (!server.enabled) return '已停用';
  if (server.status === 'ready') return '已连接';
  if (server.status === 'error') return '连接失败';
  return server.status || '未连接';
}

function mcpStatusClass(server) {
  if (!server.enabled) return 'idle';
  if (server.status === 'ready') return 'ready';
  if (server.status === 'error') return 'error';
  return 'idle';
}

function toolSwitch(name, enabled) {
  return `<label class="switch" title="${enabled ? '已启用，点击停用' : '已停用，点击启用'}">
      <input type="checkbox" data-act="tool-toggle" data-tool="${esc(name)}" ${enabled ? 'checked' : ''} />
      <span class="track"><i></i></span>
    </label>`;
}

function renderDrawer() {
  if (!state.toolbox) return;
  $$('#drawerTabs button').forEach((b) => {
    b.classList.toggle('active', b.dataset.tab === state.drawerTab);
  });
  if (state.drawerTab === 'mcp') renderMcpPanel();
  else renderToolsPanel();
}

/* ---------------- 本地工具面板 ---------------- */
function renderToolsPanel() {
  const { tools, model, cities, limits } = state.toolbox;
  const builtin = tools.filter((t) => t.source === 'builtin');
  const mcpTools = tools.filter((t) => t.source === 'mcp');

  const cards = builtin.map((t) => `
    <article class="mg-card ${t.enabled ? '' : 'is-off'}">
      <header>
        <code>${esc(t.name)}</code>
        <span class="src-badge">本地工具</span>
        ${toolSwitch(t.name, t.enabled)}
      </header>
      <p>${esc(t.description)}</p>
      <div class="params">
        ${Object.entries(t.params || {}).map(([k, v]) =>
          `<span class="tag">${esc(k)}:${esc(v.type)}${v.required ? '' : '?'}</span>`).join('')}
      </div>
      <div class="mg-actions">
        <button class="mg-btn" type="button" data-act="toggle-form">测试调用</button>
      </div>
      <form class="mg-form" data-form="local-tool" data-tool="${esc(t.name)}" hidden>
        <div class="mg-fields">${paramFields(t.params)}</div>
        <div class="mg-form-foot">
          <button class="mg-btn primary" type="submit">运行工具</button>
          <button class="mg-btn" type="button" data-act="close-form">收起</button>
        </div>
        <pre class="mg-result" hidden></pre>
      </form>
    </article>`).join('');

  $('#drawerBody').innerHTML = `
    <div class="section-label">运行时</div>
    <div class="mg-card">
      <header><code>${esc(model.name)}</code><span class="src-badge">Ollama</span></header>
      <p>${model.ok ? '模型在线，temperature=' + esc(model.temperature) : esc(model.error || '模型离线，Agent 将使用规则规划器')}。
         单任务最多 ${esc(limits.max_steps)} 步、${esc(limits.max_nudges)} 次纠偏。</p>
      <div class="params">${(model.models || []).slice(0, 6).map((m) => `<span class="tag">${esc(m)}</span>`).join('')}</div>
    </div>

    <div class="section-label">本地工具（${builtin.length}）</div>
    <p class="mg-tip">开关关闭后，该工具不会进入模型 Prompt 与规划清单；点「测试调用」仍可手动验证。</p>
    ${cards || '<div class="mg-card"><p>没有注册本地工具</p></div>'}

    <div class="section-label">MCP 工具（${mcpTools.length}）</div>
    <div class="mg-card">
      <p>MCP 工具按服务分组管理：连接的配置、连通性测试与参数说明都在「MCP 服务」标签页。</p>
      <div class="params">${mcpTools.map((t) => `<span class="tag">${esc(t.name)} · ${esc(t.server)}${t.enabled ? '' : ' · 已停用'}</span>`).join('') || '<span class="tag">暂无</span>'}</div>
      <div class="mg-actions"><button class="mg-btn primary" type="button" data-act="goto-mcp">前往 MCP 服务管理</button></div>
    </div>

    <div class="section-label">支持的城市（${cities.length}）</div>
    <div class="params">${cities.map((c) => `<span class="tag">${esc(c)}</span>`).join('')}</div>`;
}

/* ---------------- MCP 服务面板 ---------------- */
function renderMcpPanel() {
  const servers = state.mcpServers || [];
  $('#drawerBody').innerHTML = `
    <div class="mg-panel-head">
      <div>
        <h3>MCP 服务（${servers.length}）</h3>
        <p>配置保存在 mcp_servers.json；保存后自动重启服务并重新注册工具。</p>
      </div>
      <div class="mg-panel-actions">
        <button class="mg-btn primary" type="button" data-act="mcp-add">+ 新增服务</button>
        <button class="mg-btn" type="button" data-act="mcp-import">导入配置</button>
        <button class="mg-btn" type="button" data-act="mcp-reload">全部重连</button>
      </div>
    </div>
    <div id="mcpEditorSlot"></div>
    <div class="mcp-list">
      ${servers.map(serverCard).join('') || '<div class="mg-card"><p>还没有配置 MCP 服务，点「+ 新增服务」添加一个。</p></div>'}
    </div>`;
}

function serverCard(s) {
  const tools = s.tools || [];
  const info = s.server_info || {};
  const isHttp = s.type === 'streamablehttp';
  const endpoint = isHttp
    ? esc(s.url || '（未配置 url）')
    : esc((s.command || []).join(' ')) + (s.cwd ? '   (cwd: ' + esc(s.cwd) + ')' : '');
  return `
    <article class="server-card" data-server="${esc(s.name)}">
      <div class="sc-head">
        <div class="sc-title">
          <b>${esc(s.name)}</b>
          <span class="status-badge ${mcpStatusClass(s)}">${mcpStatusText(s)}</span>
          <span class="mg-hint">${isHttp ? 'streamablehttp' : 'stdio'}</span>
        </div>
        <label class="switch" title="启用 / 停用">
          <input type="checkbox" data-act="server-toggle" ${s.enabled ? 'checked' : ''} />
          <span class="track"><i></i></span>
        </label>
      </div>
      <div class="ms-meta">${tools.length} 个工具 · 协议 ${esc(s.protocol_version || '—')}${info.name ? ' · ' + esc(info.name) + ' v' + esc(info.version || '?') : ''}</div>
      <div class="ms-cmd">${endpoint}</div>
      ${s.error ? `<div class="sc-error">${esc(s.error)}</div>` : ''}
      <div class="sc-actions">
        <button class="mg-btn" type="button" data-act="server-test">测试连接</button>
        <button class="mg-btn" type="button" data-act="server-tools" data-count="${tools.length}" ${tools.length ? '' : 'disabled'}>查看工具（${tools.length}）</button>
        <button class="mg-btn" type="button" data-act="server-edit">编辑</button>
        <button class="mg-btn danger" type="button" data-act="server-delete">删除</button>
      </div>
      <div class="sc-test" hidden></div>
      <div class="sc-tools" hidden>
        ${tools.length ? tools.map((t) => mcpToolItem(s.name, t)).join('') : '<p class="mg-empty">该服务没有暴露工具</p>'}
      </div>
    </article>`;
}

function mcpToolItem(serverName, tool) {
  const params = paramsFromSchema(tool.input_schema);
  const count = Object.keys(params).length;
  const alias = tool.alias || tool.name;
  return `
    <article class="mcp-tool ${tool.enabled ? '' : 'is-off'}">
      <div class="mt-head">
        <code>${esc(tool.name)}</code>
        ${alias !== tool.name ? `<span class="mg-hint">别名 ${esc(alias)}</span>` : ''}
        <span class="mg-hint">${count} 个参数</span>
        ${toolSwitch(alias, tool.enabled)}
      </div>
      <p>${esc(tool.description || '无描述')}</p>
      <div class="params">
        ${Object.entries(params).map(([k, v]) =>
          `<span class="tag">${esc(k)}:${esc(v.type)}${v.required ? '' : '?'}</span>`).join('') || '<span class="tag">无参数</span>'}
      </div>
      <div class="mg-actions">
        <button class="mg-btn" type="button" data-act="toggle-form">调用测试</button>
      </div>
      <form class="mg-form" data-form="mcp-tool" data-server="${esc(serverName)}" data-tool="${esc(tool.name)}" hidden>
        <div class="mg-fields">${paramFields(params)}</div>
        <div class="mg-form-foot">
          <button class="mg-btn primary" type="submit">调用</button>
          <button class="mg-btn" type="button" data-act="close-form">收起</button>
        </div>
        <pre class="mg-result" hidden></pre>
      </form>
    </article>`;
}

/* ---------------- 参数表单 ---------------- */
function paramsFromSchema(schema) {
  const props = (schema && schema.properties) || {};
  const required = new Set((schema && schema.required) || []);
  const out = {};
  Object.entries(props).forEach(([key, spec]) => {
    out[key] = {
      type: spec.type || 'string',
      required: required.has(key),
      desc: spec.description || '',
    };
  });
  return out;
}

function paramFields(params) {
  const entries = Object.entries(params || {});
  if (!entries.length) return '<div class="mg-empty">该工具无需参数</div>';
  return entries.map(([key, spec]) => {
    const id = 'f-' + Math.random().toString(36).slice(2, 9);
    const type = spec.type || 'string';
    const hint = `${type}${spec.required ? ' · 必填' : ' · 可选'}`;
    let input;
    if (type === 'boolean') {
      input = `<select id="${id}" data-key="${esc(key)}" data-type="boolean">
        <option value="true">true</option><option value="false">false</option></select>`;
    } else if (type === 'array') {
      input = `<input id="${id}" data-key="${esc(key)}" data-type="array" type="text"
        placeholder="${esc(spec.desc || '多个值用英文逗号分隔')}" ${spec.required ? 'required' : ''} />`;
    } else {
      const inputType = type === 'integer' || type === 'number' ? 'number' : 'text';
      input = `<input id="${id}" data-key="${esc(key)}" data-type="${esc(type)}" type="${inputType}"
        placeholder="${esc(spec.desc || '')}" ${spec.required ? 'required' : ''} />`;
    }
    return `<div class="mg-field">
      <label for="${id}"><b>${esc(key)}</b><span>${esc(hint)}</span></label>
      ${input}
      ${spec.desc ? `<em>${esc(spec.desc)}</em>` : ''}
    </div>`;
  }).join('');
}

function collectArgs(form) {
  const args = {};
  $$('[data-key]', form).forEach((el) => {
    const key = el.dataset.key;
    const raw = el.value;
    const type = el.dataset.type;
    if (raw === '' || raw == null) return;
    if (type === 'boolean') args[key] = raw === 'true';
    else if (type === 'integer' || type === 'number') args[key] = Number(raw);
    else if (type === 'array') args[key] = raw.split(',').map((s) => s.trim()).filter(Boolean);
    else args[key] = raw;
  });
  return args;
}

/* ---------------- MCP 编辑与测试 ---------------- */
function keyValueText(map, sep) {
  return Object.entries(map || {}).map(([k, v]) => `${k}${sep} ${v}`).join('\n');
}

function parseKeyValueLines(text, sep) {
  const out = {};
  (text || '').split('\n').forEach((line) => {
    const raw = line.trim();
    if (!raw) return;
    const index = raw.indexOf(sep);
    if (index <= 0) return;
    const key = raw.slice(0, index).trim();
    const value = raw.slice(index + 1).trim();
    if (key) out[key] = value;
  });
  return out;
}

function syncTransportFields(form) {
  const type = $('[data-field="type"]', form)?.value || 'stdio';
  form.querySelectorAll('[data-transport]').forEach((box) => {
    box.hidden = box.dataset.transport !== type;
  });
}

function openMcpEditor(server) {
  const slot = $('#mcpEditorSlot');
  if (!slot) return;
  const s = server || {};
  const type = s.type || 'stdio';
  slot.innerHTML = `
    <div class="mcp-editor" data-original="${esc(s.name || '')}">
      <div class="me-head"><b>${server ? '编辑服务：' + esc(s.name) : '新增 MCP 服务'}</b></div>
      <form data-form="server-save">
        <div class="mg-fields">
          <div class="mg-field">
            <label><b>服务名</b><span>唯一标识</span></label>
            <input data-field="name" type="text" value="${esc(s.name || '')}" placeholder="例如 weather-openmeteo" required />
          </div>
          <div class="mg-field">
            <label><b>连接类型</b><span>stdio 或 HTTP</span></label>
            <select data-field="type">
              <option value="stdio" ${type === 'stdio' ? 'selected' : ''}>stdio（本地子进程）</option>
              <option value="streamablehttp" ${type === 'streamablehttp' ? 'selected' : ''}>streamablehttp（远程 URL）</option>
            </select>
          </div>
          <div class="transport-fields" data-transport="stdio" ${type === 'stdio' ? '' : 'hidden'}>
            <div class="mg-field">
              <label><b>启动命令</b><span>一行命令或数组</span></label>
              <textarea data-field="command" rows="2" placeholder="python3 -m backend.mcp.server_weather">${esc((s.command || []).join(' '))}</textarea>
              <em>相对路径以项目根目录为基准，也可以填绝对路径或带参数的完整命令。</em>
            </div>
            <div class="mg-field">
              <label><b>工作目录 cwd</b><span>可选</span></label>
              <input data-field="cwd" type="text" value="${esc(s.cwd || '')}" placeholder="留空使用项目根目录" />
            </div>
            <div class="mg-field">
              <label><b>环境变量 env</b><span>可选，每行 KEY=VALUE</span></label>
              <textarea data-field="env" rows="3" placeholder="API_KEY=xxx">${esc(keyValueText(s.env, '='))}</textarea>
            </div>
          </div>
          <div class="transport-fields" data-transport="streamablehttp" ${type === 'streamablehttp' ? '' : 'hidden'}>
            <div class="mg-field">
              <label><b>服务地址 url</b><span>JSON-RPC over HTTP</span></label>
              <input data-field="url" type="text" value="${esc(s.url || '')}" placeholder="https://mcp.mcd.cn" />
              <em>支持 application/json 与 text/event-stream 响应，会自动处理 Mcp-Session-Id。</em>
            </div>
            <div class="mg-field">
              <label><b>请求头 headers</b><span>可选，每行 KEY: VALUE</span></label>
              <textarea data-field="headers" rows="3" placeholder="Authorization: Bearer YOUR_MCP_TOKEN">${esc(keyValueText(s.headers, ':'))}</textarea>
            </div>
          </div>
          <div class="mg-field">
            <label><b>启用</b><span>停用后不启动</span></label>
            <select data-field="enabled">
              <option value="true" ${s.enabled === false ? '' : 'selected'}>启用</option>
              <option value="false" ${s.enabled === false ? 'selected' : ''}>停用</option>
            </select>
          </div>
        </div>
        <div class="mg-form-foot">
          <button class="mg-btn primary" type="submit">保存并重连</button>
          <button class="mg-btn" type="button" data-act="server-probe">测试当前配置</button>
          <button class="mg-btn" type="button" data-act="editor-close">取消</button>
        </div>
        <pre class="mg-result" hidden></pre>
        <div class="mg-test" hidden></div>
      </form>
    </div>`;
  syncTransportFields($('form', slot));
  slot.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function openMcpImport() {
  const slot = $('#mcpEditorSlot');
  if (!slot) return;
  slot.innerHTML = `
    <div class="mcp-editor">
      <div class="me-head"><b>导入标准 MCP 配置</b></div>
      <form data-form="mcp-import">
        <div class="mg-field">
          <label><b>配置 JSON</b><span>兼容 mcpServers 写法</span></label>
          <textarea data-field="config" rows="12" required placeholder='{"mcpServers": {"mcd-mcp": {"type": "streamablehttp", "url": "https://mcp.mcd.cn", "headers": {"Authorization": "Bearer YOUR_MCP_TOKEN"}}}}'></textarea>
          <em>支持 stdio（command / args / env）与 streamablehttp（url / headers）。同名服务会被覆盖，新服务追加。</em>
        </div>
        <div class="mg-form-foot">
          <button class="mg-btn primary" type="submit">导入并重连</button>
          <button class="mg-btn" type="button" data-act="editor-close">取消</button>
        </div>
        <pre class="mg-result" hidden></pre>
      </form>
    </div>`;
  slot.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function readServerForm(form) {
  const field = (name) => ($(`[data-field="${name}"]`, form)?.value || '').trim();
  const type = field('type') || 'stdio';
  const base = { name: field('name'), type, enabled: field('enabled') !== 'false' };
  if (type === 'streamablehttp') {
    return { ...base, url: field('url'), headers: parseKeyValueLines(field('headers'), ':') };
  }
  const env = parseKeyValueLines(field('env'), '=');
  return {
    ...base,
    command: field('command'),
    cwd: field('cwd') || null,
    ...(Object.keys(env).length ? { env } : {}),
  };
}

function testReport(data) {
  const tools = data.tools || [];
  const typeLabel = data.type === 'streamablehttp' ? 'streamablehttp' : 'stdio';
  return `
    <div class="test-line ${data.ok ? 'ok' : 'bad'}">${data.ok ? '连接成功' : '连接失败'} · 状态 ${esc(data.status || 'unknown')} · ${typeLabel}</div>
    <div class="ms-meta">${esc(data.server_info?.name || data.name || '')} ${data.server_info?.version ? 'v' + esc(data.server_info.version) : ''} · 协议 ${esc(data.protocol_version || '—')} · ${tools.length} 个工具</div>
    ${tools.length ? `<div class="params">${tools.map((t) => `<span class="tag">${esc(t.name)}</span>`).join('')}</div>` : ''}
    ${data.error ? `<pre class="mg-result is-error">${esc(data.error)}</pre>` : ''}
    ${(data.stderr_tail || []).length ? `<pre class="mg-result">${esc((data.stderr_tail || []).join('\n'))}</pre>` : ''}`;
}

async function probeSavedServer(btn) {
  const card = btn.closest('.server-card');
  const name = card && card.dataset.server;
  const box = card && $('.sc-test', card);
  if (!name || !box) return;
  box.hidden = false;
  box.innerHTML = '<div class="mg-loading">正在启动服务并握手…</div>';
  btn.disabled = true;
  try {
    const data = await api('/api/mcp/test', { method: 'POST', body: JSON.stringify({ name }) });
    box.innerHTML = testReport(data);
  } catch (err) {
    box.innerHTML = `<pre class="mg-result is-error">${esc(err.message)}</pre>`;
  } finally {
    btn.disabled = false;
  }
}

async function probeEditor(btn) {
  const form = btn.closest('form');
  const cfg = readServerForm(form);
  if (cfg.type === 'streamablehttp' ? !cfg.url : !cfg.command) {
    toast(cfg.type === 'streamablehttp' ? '请先填写服务地址 url' : '请先填写启动命令', 'error');
    return;
  }
  const box = $('.mg-test', form);
  const pre = $('.mg-result', form);
  if (pre) { pre.hidden = true; pre.textContent = ''; }
  if (box) { box.hidden = false; box.innerHTML = '<div class="mg-loading">正在连接并握手…</div>'; }
  btn.disabled = true;
  try {
    const data = await api('/api/mcp/test', {
      method: 'POST',
      body: JSON.stringify({ ...cfg, name: cfg.name || '临时测试' }),
    });
    if (box) box.innerHTML = testReport(data);
  } catch (err) {
    if (box) box.innerHTML = `<pre class="mg-result is-error">${esc(err.message)}</pre>`;
  } finally {
    btn.disabled = false;
  }
}

async function runFormRequest(form, btn, path, body, pick) {
  const pre = $('.mg-result', form);
  if (btn) btn.disabled = true;
  if (pre) {
    pre.hidden = false;
    pre.classList.remove('is-error');
    pre.textContent = '执行中…';
  }
  try {
    const data = await api(path, { method: 'POST', body: JSON.stringify(body) });
    if (pre) pre.textContent = JSON.stringify(pick(data), null, 2);
  } catch (err) {
    if (pre) {
      pre.hidden = false;
      pre.classList.add('is-error');
      pre.textContent = '调用失败：' + err.message;
    }
    toast('调用失败：' + err.message, 'error');
  } finally {
    if (btn) btn.disabled = false;
  }
}

/* ---------------- 抽屉事件 ---------------- */
async function onDrawerClick(e) {
  const btn = e.target.closest('button[data-act]');
  if (!btn) return;
  const act = btn.dataset.act;

  if (act === 'toggle-form' || act === 'close-form') {
    const host = btn.closest('.mg-card, .mcp-tool');
    const form = host && $('.mg-form', host);
    if (!form) return;
    const open = act === 'close-form' ? false : form.hidden;
    form.hidden = !open;
    const toggle = host.querySelector('[data-act="toggle-form"]');
    if (toggle) toggle.textContent = open ? '收起参数' : (form.dataset.form === 'mcp-tool' ? '调用测试' : '测试调用');
    return;
  }

  if (act === 'goto-mcp') {
    state.drawerTab = 'mcp';
    renderDrawer();
    return;
  }
  if (act === 'mcp-add') { openMcpEditor(null); return; }
  if (act === 'mcp-import') { openMcpImport(); return; }
  if (act === 'editor-close') {
    const slot = $('#mcpEditorSlot');
    if (slot) slot.innerHTML = '';
    return;
  }
  if (act === 'mcp-reload') {
    btn.disabled = true;
    btn.textContent = '重连中…';
    try {
      await api('/api/mcp/reload', { method: 'POST' });
      await loadToolbox();
      toast('MCP 已全部重连');
    } catch (err) {
      toast('重连失败：' + err.message, 'error');
    }
    return;
  }
  if (act === 'server-test') { await probeSavedServer(btn); return; }
  if (act === 'server-probe') { await probeEditor(btn); return; }

  const card = btn.closest('.server-card');
  const name = card && card.dataset.server;

  if (act === 'server-tools') {
    const box = card && $('.sc-tools', card);
    if (!box) return;
    box.hidden = !box.hidden;
    btn.textContent = box.hidden ? `查看工具（${btn.dataset.count}）` : '收起工具';
    return;
  }
  if (act === 'server-edit') {
    const server = (state.mcpServers || []).find((s) => s.name === name);
    if (server) openMcpEditor(server);
    return;
  }
  if (act === 'server-delete') {
    if (!name || !confirm(`确定删除 MCP 服务「${name}」？`)) return;
    btn.disabled = true;
    try {
      await api('/api/mcp/servers/' + encodeURIComponent(name), { method: 'DELETE' });
      toast('已删除 ' + name);
      await loadToolbox();
    } catch (err) {
      btn.disabled = false;
      toast('删除失败：' + err.message, 'error');
    }
  }
}

async function onDrawerSubmit(e) {
  const form = e.target.closest('form[data-form]');
  if (!form) return;
  e.preventDefault();
  const kind = form.dataset.form;
  const btn = $('button[type="submit"]', form);

  if (kind === 'local-tool') {
    await runFormRequest(
      form, btn,
      '/api/tools/' + encodeURIComponent(form.dataset.tool) + '/test',
      { args: collectArgs(form) },
      (data) => data.result ?? data,
    );
    return;
  }
  if (kind === 'mcp-tool') {
    await runFormRequest(
      form, btn, '/api/mcp/call',
      { server: form.dataset.server, tool: form.dataset.tool, args: collectArgs(form) },
      (data) => data.result ?? data,
    );
    return;
  }
  if (kind === 'server-save') {
    const cfg = readServerForm(form);
    if (!cfg.name || (cfg.type === 'streamablehttp' ? !cfg.url : !cfg.command)) {
      toast('请填写服务名，以及启动命令或 URL', 'error');
      return;
    }
    const editor = form.closest('.mcp-editor');
    const original = (editor && editor.dataset.original) || '';
    btn.disabled = true;
    try {
      await api('/api/mcp/servers', {
        method: 'POST',
        body: JSON.stringify({ ...cfg, original_name: original || null }),
      });
      toast('已保存并重连：' + cfg.name);
      await loadToolbox();
    } catch (err) {
      btn.disabled = false;
      const pre = $('.mg-result', form);
      if (pre) {
        pre.hidden = false;
        pre.classList.add('is-error');
        pre.textContent = err.message;
      }
      toast('保存失败：' + err.message, 'error');
    }
    return;
  }

  if (kind === 'mcp-import') {
    const raw = ($('[data-field="config"]', form)?.value || '').trim();
    if (!raw) { toast('请先粘贴 MCP 配置 JSON', 'error'); return; }
    let parsed;
    try {
      parsed = JSON.parse(raw);
    } catch (err) {
      toast('JSON 解析失败：' + err.message, 'error');
      return;
    }
    btn.disabled = true;
    try {
      const data = await api('/api/mcp/import', {
        method: 'POST',
        body: JSON.stringify(parsed),
      });
      toast('已导入：' + (data.imported || []).join('、'));
      await loadToolbox();
    } catch (err) {
      btn.disabled = false;
      const pre = $('.mg-result', form);
      if (pre) {
        pre.hidden = false;
        pre.classList.add('is-error');
        pre.textContent = err.message;
      }
      toast('导入失败：' + err.message, 'error');
    }
  }
}

async function onDrawerChange(e) {
  const typeSelect = e.target.closest('select[data-field="type"]');
  if (typeSelect) {
    syncTransportFields(typeSelect.closest('form'));
    return;
  }

  const toolInput = e.target.closest('input[data-act="tool-toggle"]');
  if (toolInput) {
    const toolName = toolInput.dataset.tool;
    if (!toolName) return;
    toolInput.disabled = true;
    try {
      const data = await api('/api/tools/' + encodeURIComponent(toolName) + '/toggle', {
        method: 'POST',
        body: JSON.stringify({ enabled: toolInput.checked }),
      });
      toast(data.enabled ? `${toolName} 已启用` : `${toolName} 已停用，模型不再加载`);
      await loadToolbox();
    } catch (err) {
      toolInput.checked = !toolInput.checked;
      toolInput.disabled = false;
      toast('切换失败：' + err.message, 'error');
    }
    return;
  }

  const input = e.target.closest('input[data-act="server-toggle"]');
  if (!input) return;
  const card = input.closest('.server-card');
  const name = card && card.dataset.server;
  if (!name) return;
  input.disabled = true;
  try {
    await api('/api/mcp/servers/' + encodeURIComponent(name) + '/toggle', {
      method: 'POST',
      body: JSON.stringify({ enabled: input.checked }),
    });
    toast(`${name} 已${input.checked ? '启用' : '停用'}`);
    await loadToolbox();
  } catch (err) {
    input.checked = !input.checked;
    input.disabled = false;
    toast('切换失败：' + err.message, 'error');
  }
}

/* ---------------- 任务列表 ---------------- */
async function loadTasks() {
  try {
    const data = await api('/api/tasks');
    state.tasks = data.items || [];
  } catch (_) {
    state.tasks = [];
  }
  renderTaskList();
}

function renderTaskList() {
  const box = $('#taskList');
  if (!state.tasks.length) {
    box.innerHTML = `<div style="padding:14px 10px;color:var(--muted-2);font-size:12px;line-height:1.7">
      还没有任务。<br>在中间输入一句出行需求，Agent 的每一步都会记录在这里。</div>`;
    return;
  }
  box.innerHTML = state.tasks.map((t) => `
    <button class="task-item ${t.id === state.currentId ? 'active' : ''}" data-id="${esc(t.id)}">
      <div class="ti-title">${esc(t.title || t.question || '未命名任务')}</div>
      <div class="ti-meta">
        <span class="status-dot ${esc(t.status || '')}"></span>
        <span>${esc(t.step_count || 0)} 步</span>
        <span>${esc(fmtDate(t.created_at))}</span>
        ${t.stats?.duration_ms ? `<span>${(t.stats.duration_ms / 1000).toFixed(1)}s</span>` : ''}
      </div>
    </button>`).join('');

  $$('.task-item', box).forEach((btn) => {
    btn.addEventListener('click', () => selectTask(btn.dataset.id));
  });
}

/* ---------------- 会话渲染 ---------------- */
function showWelcome() {
  const msgs = $('#messages');
  msgs.innerHTML = `
    <div class="welcome">
      <div class="hello">本地模型 · 工具调用 · 可查看轨迹</div>
      <h2>把一句话需求，变成<em>有据可依</em>的旅行攻略</h2>
      <p>旅小行会先解析你的需求，再依次调用天气、车票、景点、路线、预算等工具，
         通过 MCP 协议补充美食与贴士，最后把真实数据组装成行程卡片。
         右侧可以看到每一次模型决策和工具调用的完整轨迹。</p>
      <div class="capability-grid">
        <div class="cap"><b>天气判断</b><span>按城市气候区生成当日天气与穿衣建议</span></div>
        <div class="cap"><b>车票查询</b><span>本地高铁/航班时刻表，含票价与余票</span></div>
        <div class="cap"><b>景点与路线</b><span>按偏好选景点，最近邻算法排每日路线</span></div>
        <div class="cap"><b>MCP 扩展</b><span>美食、贴士、行李清单来自独立 MCP 服务</span></div>
      </div>
    </div>`;
  state.agentMsg = null;
}

function clearChat() { $('#messages').innerHTML = ''; }

function scrollBottom() {
  const msgs = $('#messages');
  msgs.scrollTop = msgs.scrollHeight;
}

function addUserMessage(text) {
  const wrap = document.createElement('div');
  wrap.className = 'msg-user';
  wrap.innerHTML = `<div class="bubble">${esc(text)}</div>`;
  $('#messages').appendChild(wrap);
  scrollBottom();
}

function createAgentMessage() {
  const wrap = document.createElement('div');
  wrap.className = 'msg-agent';
  wrap.innerHTML = `
    <div class="agent-head">
      <div class="avatar">
        <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M16 8l-2.4 5.6L8 16l2.4-5.6L16 8Z"/></svg>
      </div>
      <div>
        <div class="agent-name">旅小行</div>
        <div class="agent-sub">Qwen3-0.6B · 工具调用 Agent</div>
      </div>
    </div>
    <div class="agent-body">
      <div class="thinking" data-role="status">
        <span class="bars"><i></i><i></i><i></i></span>
        <span data-role="status-text">正在解析需求…</span>
      </div>
    </div>`;
  $('#messages').appendChild(wrap);
  state.agentMsg = wrap;
  scrollBottom();
  return wrap;
}

function setAgentStatus(text) {
  if (!state.agentMsg) return;
  const el = $('[data-role="status-text"]', state.agentMsg);
  if (el) el.textContent = text;
  scrollBottom();
}

function renderAgentResult(result) {
  if (!state.agentMsg) createAgentMessage();
  const body = $('.agent-body', state.agentMsg);

  if (result.error) {
    body.innerHTML = `
      <div class="agent-error">
        <div class="ae-head"><span class="ae-badge">未能完成</span></div>
        <p class="ae-text">${esc(result.summary || '这次没能完成规划，请换个说法再试。')}</p>
        <p class="ae-hint">可以补充出发城市、日期、天数或人数后重试，也可以点右上角「新会话」重新开始。</p>
      </div>`;
    scrollBottom();
    return;
  }

  const summary = result.summary || '';
  const note = result.note || '';
  const chips = (result.highlights || []).map((h) =>
    `<div class="chip"><b>${esc(h.label)}</b><span>${esc(h.value)}</span></div>`).join('');

  body.innerHTML = `
    <div>
      <div class="summary">${esc(summary)}</div>
      ${note ? `<div class="agent-note"><b>Agent 补充</b>${esc(note)}</div>` : ''}
      <div class="summary-source">摘要由后端模板按工具返回值生成 · 所有数字来自工具返回${
        result.note_source === 'model' ? ' · 补充建议由本地模型生成，且已通过“不含数字”校验' : ''}</div>
    </div>
    ${chips ? `<div class="highlights">${chips}</div>` : ''}
    <div class="cards">${(result.sections || []).map(renderCard).join('')}</div>`;
  scrollBottom();
}

/* ---------------- 卡片渲染 ---------------- */
function renderCard(section) {
  const title = esc(section.title || section.type);
  const renderer = CARD_RENDERERS[section.type];
  const inner = renderer ? renderer(section.data || {}) : `<pre class="raw-view">${esc(JSON.stringify(section.data, null, 2))}</pre>`;
  return `<div class="card">
    <div class="card-head"><h3>${title}</h3></div>
    <div class="card-body">${inner}</div>
  </div>`;
}

const CARD_RENDERERS = {
  overview(d) {
    const notes = (d.notes || []).map(esc).join(' · ');
    return `
      <div class="ov-route">
        <span>${esc(d.from_city)}</span>
        <svg class="arrow" viewBox="0 0 34 14"><path d="M1 7h30M25 2l6 5-6 5"/></svg>
        <span>${esc(d.to_city)}</span>
      </div>
      <div class="ov-meta">
        <span class="tag strong">${esc(d.date)} ${esc(d.weekday)}</span>
        <span class="tag">${esc(d.days)} 天</span>
        <span class="tag">${esc(d.travelers)} 人</span>
        <span class="tag">偏好 ${esc(d.preference)}</span>
      </div>
      ${notes ? `<div class="ov-notes">解析备注：${notes}</div>` : ''}`;
  },

  weather(d) {
    const outlook = (d.outlook || []).map((o) => `
      <div class="wx-day">
        <b>${esc(o.weekday)}</b>
        ${esc(o.condition)}<br>
        ${esc(o.temp_low)}~${esc(o.temp_high)}°
      </div>`).join('');
    return `
      <div class="weather">
        <div class="wx-icon">${weatherIcon(d.condition)}</div>
        <div class="wx-main">
          <div class="wx-temp">${esc(d.temp_low)}° ~ ${esc(d.temp_high)}°</div>
          <div class="wx-desc">${esc(d.condition)} · 降水概率 ${esc(d.rain_prob)}% · 风 ${esc(d.wind_level)} 级 · 湿度 ${esc(d.humidity)}% · AQI ${esc(d.aqi)}</div>
        </div>
        <div class="wx-advice">${esc(d.advice)}</div>
        ${outlook ? `<div class="wx-outlook">${outlook}</div>` : ''}
      </div>`;
  },

  transport(d) {
    const rows = (d.options || []).map((o, i) => `
      <div class="tr-opt ${i === 0 ? 'best' : ''}">
        <span class="mode-badge ${o.mode === '飞机' ? 'plane' : ''}">${esc(o.mode)}</span>
        <span class="tr-no">${esc(o.no)}</span>
        <span class="tr-time"><b>${esc(o.depart)}</b> → <b>${esc(o.arrive)}</b> · ${esc(o.duration_min)} 分钟</span>
        <span class="tr-price"><b>${money(o.price)}</b><small class="${o.seats === '紧张' || o.seats === '候补' ? 'seats tight' : 'seats'}">${esc(o.seats)}</small></span>
      </div>`).join('');
    return `<div class="tr-options">${rows}</div>
      <div class="ov-notes">${esc(d.from_city)} → ${esc(d.to_city)} · ${esc(d.date)} · ${esc(d.note || '')}</div>`;
  },

  attractions(d) {
    const items = (d.items || []).map((a) => `
      <div class="attr">
        <div class="attr-top">
          <span class="attr-name">${esc(a.name)}</span>
          <span class="rating">${esc(a.rating)} 分</span>
        </div>
        <div class="attr-tags">${(a.tags || []).map((t) => `<span>${esc(t)}</span>`).join('')}</div>
        <div class="attr-meta">
          <span>门票 <b>${a.ticket ? money(a.ticket) : '免费'}</b></span>
          <span>建议 <b>${esc(a.hours)}h</b></span>
          <span>最佳 <b>${esc(a.best_time)}</b></span>
        </div>
        ${a.note ? `<div class="attr-note">${esc(a.note)}</div>` : ''}
      </div>`).join('');
    return `<div class="attr-grid">${items}</div>
      <div class="ov-notes">偏好：${esc(d.prefer)} · ${esc(d.note || '')}</div>`;
  },

  route(d) {
    const days = (d.plan || []).map((day) => {
      const rows = (day.spots || []).map((s, i) => {
        const leg = (day.legs || [])[i];
        const legHtml = leg ? `<div class="leg">
            <span class="line"></span>
            <span>${esc(leg.mode)} ${esc(leg.distance_km)}km · 约 ${esc(leg.minutes)} 分钟</span>
          </div>` : '';
        return `${legHtml}
          <div class="stop">
            <span class="stop-dot"></span>
            <span class="stop-name">${esc(s.name)}</span>
            <span class="stop-time">${esc(s.best_time)} · ${esc(s.hours)}h</span>
          </div>`;
      }).join('');
      return `<div class="day-block">
        <div class="day-title"><b>Day ${esc(day.day)}</b>${(day.spots || []).length} 个景点</div>
        <div class="legs">${rows}</div>
        <div class="day-foot">游玩 ${esc(day.visit_hours)}h · 通勤 ${esc(day.transfer_minutes)} 分钟 · 移动 ${esc(day.total_km)}km</div>
      </div>`;
    }).join('');
    return days + `<div class="ov-notes">${esc(d.note || '')}</div>`;
  },

  food(d) {
    const rows = (d.foods || []).map((f) => `
      <div class="food-row">
        <span class="food-name">${esc(f.name)}</span>
        <span class="food-desc">${esc(f.desc)}</span>
        <span class="food-price">${money(f.price)}</span>
      </div>`).join('');
    return `${rows}<div class="ov-notes">${esc(d.city)} 参考人均 ${money(d.estimated_cost)} · ${esc(d.tip || '')}</div>`;
  },

  tips(d) {
    const tips = (d.tips || []).map((t) => `<li>${esc(t)}</li>`).join('');
    const packing = Object.entries(d.packing || {}).map(([k, v]) => `
      <div class="pack-group"><b>${esc(k)}</b><p>${(v || []).map(esc).join('、')}</p></div>`).join('');
    return `<div class="tips-grid">
      <div>${tips ? `<ul class="tip-list">${tips}</ul>` : '<div class="ov-notes">暂无贴士</div>'}</div>
      <div>${packing || ''}</div>
    </div>`;
  },

  budget(d) {
    const rows = (d.breakdown || []).map((b) => `
      <div class="budget-row">
        <span class="b-item">${esc(b.item)}</span>
        <span class="b-note">${esc(b.note)}</span>
        <span class="b-amount">${money(b.amount)}</span>
      </div>`).join('');
    return `<div class="budget-rows">${rows}</div>
      <div class="budget-total">
        <div>
          <div class="bt-label">${esc(d.days)} 天 · ${esc(d.travelers)} 人 合计</div>
          <div class="bt-sub">${esc(d.note || '')}</div>
        </div>
        <div style="text-align:right">
          <div class="bt-value">${money(d.total)}</div>
          <div class="bt-sub">人均 ${money(d.per_person)}</div>
        </div>
      </div>`;
  },
};

function weatherIcon(condition = '') {
  const c = String(condition);
  const sun = '<circle cx="16" cy="16" r="6"/><path d="M16 4v3M16 25v3M4 16h3M25 16h3M7.5 7.5l2 2M22.5 22.5l2 2M24.5 7.5l-2 2M9.5 22.5l-2 2"/>';
  const cloud = '<path d="M9 22h13a4.5 4.5 0 0 0 .6-8.96A6.5 6.5 0 0 0 10.4 12 5 5 0 0 0 9 22Z"/>';
  if (c.includes('雪')) return `<svg viewBox="0 0 32 32">${cloud}<path d="M11 26v2M16 26v2M21 26v2"/></svg>`;
  if (c.includes('雨')) return `<svg viewBox="0 0 32 32">${cloud}<path d="M11 26l-1 2M16 26l-1 2M21 26l-1 2"/></svg>`;
  if (c.includes('晴')) return `<svg viewBox="0 0 32 32">${sun}</svg>`;
  if (c.includes('阴')) return `<svg viewBox="0 0 32 32"><path d="M16 8a6 6 0 1 1 0 12 6 6 0 0 1 0-12Z" opacity=".5"/><path d="M9 22h13a4.5 4.5 0 0 0 .6-8.96A6.5 6.5 0 0 0 10.4 12 5 5 0 0 0 9 22Z"/></svg>`;
  return `<svg viewBox="0 0 32 32"><circle cx="21" cy="11" r="4"/><path d="M9 23h13a4.5 4.5 0 0 0 .6-8.96A6.5 6.5 0 0 0 10.4 13 5 5 0 0 0 9 23Z"/></svg>`;
}

/* ---------------- 任务执行与 SSE ---------------- */
function newSession() {
  if (state.running) { toast('当前任务还在执行，请稍候', 'error'); return; }
  if (state.es) { state.es.close(); state.es = null; }
  state.currentId = null;
  state.task = null;
  state.steps = [];
  state.stats = {};
  state.agentMsg = null;
  if (location.hash) history.replaceState(null, '', location.pathname + location.search);
  clearChat();
  showWelcome();
  resetTraceView('—');
  $('#traceStats').innerHTML = '';
  $('#traceBody').innerHTML = `<div class="empty"><p>发送一个需求，这里实时展示 Agent 的每一步：解析 → 决策 → 工具调用 → 结果 → 组装</p></div>`;
  setRunning(false);
  renderTaskList();
  closeDrawer();
  $('#input').focus();
  toast('已开启新会话');
}

async function sendMessage(text) {
  clearChat();
  addUserMessage(text);
  createAgentMessage();
  setAgentStatus('正在创建任务…');
  setRunning(true);

  try {
    const created = await api('/api/tasks', {
      method: 'POST',
      body: JSON.stringify({ question: text }),
    });
    state.currentId = created.id;
    history.replaceState(null, '', '#/task/' + created.id);
    state.task = null;
    state.steps = [];
    state.stats = {};
    resetTraceView(created.id);
    renderTaskList();
    openStream(created.id);
    $('#input').value = '';
    $('#input').style.height = 'auto';
  } catch (err) {
    setAgentStatus('创建任务失败：' + err.message);
    setRunning(false);
    toast(err.message, 'error');
  }
}

function setRunning(running) {
  state.running = running;
  $('#sendBtn').disabled = running;
}

function openStream(taskId) {
  if (state.es) state.es.close();
  const es = new EventSource(`/api/tasks/${taskId}/stream`);
  state.es = es;

  es.onmessage = (evt) => {
    let payload;
    try { payload = JSON.parse(evt.data); } catch (_) { return; }
    if (payload.task_id && payload.task_id !== state.currentId) return;
    handleEvent(payload);
  };

  es.onerror = () => {
    // 服务端正常结束时会关闭连接，这里把残留状态收尾
    if (state.running) { setRunning(false); }
    es.close();
    if (state.es === es) state.es = null;
  };
}

function handleEvent(payload) {
  switch (payload.type) {
    case 'task':
      if (payload.title) {
        $('#traceTaskId').textContent = payload.task_id;
        if (state.agentMsg) {
          $('.agent-sub', state.agentMsg).textContent = payload.title;
        }
      }
      break;

    case 'step':
      state.steps.push(payload.step);
      if (payload.stats) state.stats = payload.stats;
      appendStep(payload.step);
      renderStats();
      updateThinking(payload.step);
      break;

    case 'result':
      renderAgentResult(payload.result);
      if (state.task) state.task.result = payload.result;
      break;

    case 'done':
      state.stats = payload.stats || state.stats;
      renderStats();
      setRunning(false);
      if (payload.status === 'error') {
        toast('未能完成：' + (payload.error || '请查看右侧轨迹'), 'error');
      }
      if (state.es) { state.es.close(); state.es = null; }
      finishAgentMessage();
      loadTasks();
      break;

    case 'error':
      toast(payload.message || '任务出错', 'error');
      setRunning(false);
      break;
  }
}

function updateThinking(step) {
  if (!state.agentMsg) return;
  const el = $('[data-role="status-text"]', state.agentMsg);
  if (!el) return;
  const map = {
    parse: '正在理解需求…',
    plan: '正在生成待办清单…',
    mcp: '正在连接 MCP 工具…',
    llm_call: '本地模型正在决策…',
    decision: '正在执行决策…',
    tool_call: `正在调用 ${step.data?.tool || '工具'}…`,
    tool_result: '正在整理工具返回…',
    planner: '模型未完成，规则规划器补齐中…',
    summary: '正在撰写行程总结…',
    compose: '正在组装行程卡片…',
  };
  if (map[step.kind]) el.textContent = map[step.kind];
  scrollBottom();
}

function finishAgentMessage() {
  if (!state.agentMsg) return;
  const status = $('[data-role="status"]', state.agentMsg);
  if (status) status.remove();
}

/* ---------------- 轨迹渲染 ---------------- */
function resetTraceView(taskId) {
  $('#traceTaskId').textContent = taskId;
  $('#traceBody').innerHTML = '';
  renderStats();
  state.tab = 'timeline';
  $$('#traceTabs button').forEach((b) => b.classList.toggle('active', b.dataset.tab === 'timeline'));
  state.filter = 'all';
  $$('#traceFilter button[data-filter]').forEach((b) => b.classList.toggle('active', b.dataset.filter === 'all'));
}

function renderStats() {
  const s = state.stats || {};
  const tokens = (s.prompt_tokens || 0) + (s.completion_tokens || 0);
  const duration = s.duration_ms ? (s.duration_ms / 1000).toFixed(1) + 's' : '—';
  $('#traceStats').innerHTML = `
    <span class="stat">步骤 <b>${state.steps.length}</b></span>
    <span class="stat">模型 <b>${s.llm_calls || 0}</b></span>
    <span class="stat">工具 <b>${s.tool_calls || 0}</b></span>
    <span class="stat">MCP <b>${s.mcp_calls || 0}</b></span>
    <span class="stat">纠偏 <b>${s.nudges || 0}</b></span>
    <span class="stat">Token <b>${tokens}</b></span>
    <span class="stat">耗时 <b>${duration}</b></span>`;
}

function stepGroup(step) {
  return KIND_GROUP[step.kind] || 'other';
}

function visible(step) {
  if (state.filter === 'all') return true;
  if (state.filter === 'mcp') {
    return step.kind === 'mcp' || (step.data && String(step.data.source || '').includes('MCP'));
  }
  return stepGroup(step) === state.filter;
}

function stepNode(step) {
  const cls = KIND_CLASS[step.kind] || '';
  const label = KIND_LABEL[step.kind] || step.kind;
  const hasData = step.data !== undefined && step.data !== null;
  const tokens = step.data && (step.data.prompt_tokens || step.data.completion_tokens)
    ? `<span class="tok">${(step.data.prompt_tokens || 0)}+${step.data.completion_tokens || 0} tok</span>` : '';
  const duration = step.duration_ms ? `<span class="tok">${step.duration_ms}ms</span>` : '';
  return `<div class="step k-${cls}" data-kind="${esc(step.kind)}">
    <div class="step-head">
      <span class="kind ${cls}">${esc(label)}</span>
      <span class="step-title">${esc(step.title)}</span>
      ${tokens}${duration}
      <span class="step-time">+${((step.t_ms || 0) / 1000).toFixed(2)}s</span>
    </div>
    ${step.detail ? `<div class="step-detail clamp">${esc(step.detail)}</div>` : ''}
    ${hasData ? `<button class="step-toggle">展开数据</button>
      <div class="step-data"><pre>${esc(JSON.stringify(step.data, null, 2))}</pre></div>` : ''}
  </div>`;
}

function appendStep(step) {
  if (state.tab !== 'timeline') { renderRaw(); return; }
  let timeline = $('#timeline');
  if (!timeline) {
    $('#traceBody').innerHTML = '<div class="timeline" id="timeline"></div>';
    timeline = $('#timeline');
  }
  if (!visible(step)) return;
  const holder = document.createElement('div');
  holder.innerHTML = stepNode(step);
  const node = holder.firstElementChild;
  timeline.appendChild(node);
  $('.step-toggle', node)?.addEventListener('click', () => {
    const data = $('.step-data', node);
    const open = data.classList.toggle('open');
    $('.step-toggle', node).textContent = open ? '收起数据' : '展开数据';
  });
  const body = $('#traceBody');
  body.scrollTop = body.scrollHeight;
}

function renderTrace() {
  if (state.tab === 'raw') { renderRaw(); return; }
  if (!state.steps.length) {
    $('#traceBody').innerHTML = `<div class="empty"><p>任务已创建，等待 Agent 的下一步…</p></div>`;
    return;
  }
  const list = state.steps.filter(visible);
  if (!list.length) {
    $('#traceBody').innerHTML = `<div class="empty"><p>该筛选条件下没有步骤</p></div>`;
    return;
  }
  $('#traceBody').innerHTML = `<div class="timeline" id="timeline">${list.map(stepNode).join('')}</div>`;
  $$('#timeline .step').forEach((node, i) => {
    const btn = $('.step-toggle', node);
    if (btn) {
      btn.addEventListener('click', () => {
        const data = $('.step-data', node);
        const open = data.classList.toggle('open');
        btn.textContent = open ? '收起数据' : '展开数据';
      });
    }
  });
  const body = $('#traceBody');
  body.scrollTop = body.scrollHeight;
}

function renderRaw() {
  const payload = state.task
    ? { ...state.task, steps: state.steps, stats: state.stats }
    : { task_id: state.currentId, steps: state.steps, stats: state.stats };
  $('#traceBody').innerHTML = `<pre class="raw-view">${esc(JSON.stringify(payload, null, 2))}</pre>`;
}

function downloadTrace() {
  if (!state.currentId) { toast('还没有选中的任务'); return; }
  const payload = state.task
    ? { ...state.task, steps: state.steps, stats: state.stats }
    : { task_id: state.currentId, steps: state.steps, stats: state.stats };
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `trace-${state.currentId}.json`;
  a.click();
  URL.revokeObjectURL(url);
  toast('轨迹 JSON 已导出');
}

/* ---------------- 历史任务 ---------------- */
async function selectTask(taskId) {
  if (state.running && taskId !== state.currentId) { toast('当前任务还在执行，请稍候', 'error'); return; }
  closeDrawer();
  state.currentId = taskId;
  if (location.hash !== '#/task/' + taskId) {
    history.replaceState(null, '', '#/task/' + taskId);
  }

  let task;
  try {
    task = await api(`/api/tasks/${taskId}`);
  } catch (err) {
    toast('加载任务失败：' + err.message, 'error');
    return;
  }

  state.task = task;
  state.steps = (task.steps || []).slice();
  state.stats = task.stats || {};

  clearChat();
  addUserMessage(task.question || task.title || '');

  if (task.status === 'running') {
    createAgentMessage();
    setAgentStatus('任务执行中…');
    setRunning(true);
    resetTraceView(taskId);
    renderTrace();
    renderStats();
    openStream(taskId);
  } else {
    createAgentMessage();
    if (task.result) {
      finishAgentMessage();
      renderAgentResult(task.result);
    } else if (task.status === 'error') {
      finishAgentMessage();
      renderAgentResult({ error: true, summary: '任务失败：' + (task.error || '未知错误') });
    } else {
      setAgentStatus('任务已结束，无结果');
    }
    resetTraceView(taskId);
    renderTrace();
    renderStats();
    setRunning(false);
  }

  renderTaskList();
  if (window.innerWidth <= 1040) {
    $('#shell').classList.remove('trace-hidden');
    $('#traceToggle').textContent = '隐藏轨迹';
  }
}

/* 启动 */
init();
