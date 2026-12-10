'use strict';

// DSH serves this as a classic script. Only platform seed modules are
// available to require(); htm is not one of them, so this panel is written
// with plain React.createElement calls.
window.__ModuleLoader__.load({
  id: '@local/aimem-memory',
  factory(require) {
    const loaded = require('react');
    const React = loaded && loaded.createElement ? loaded : loaded.default;
    const h = React.createElement;
    const { useCallback, useEffect, useMemo, useRef, useState } = React;

    const NS = 'aimem.panel';
    const MARK = '@' + 'aimem';
    const FONT = 'var(--dsw-font-family, system-ui, "Segoe UI", "Microsoft YaHei", sans-serif)';
    const TEXT = 'var(--dsw-alias-label-primary, #1f2329)';
    const MUTED = 'var(--dsw-alias-label-secondary, #646a73)';
    const FAINT = 'var(--dsw-alias-label-tertiary, #8f959e)';
    const LINE = 'var(--dsw-alias-border-l2, rgba(31,35,41,.12))';
    const CARD = 'var(--dsw-alias-card-fill, rgba(31,35,41,.035))';
    const ACCENT = 'var(--dsw-alias-state-business-primary, #3370ff)';
    const DANGER = 'var(--dsw-alias-state-error-primary, #d83931)';
    const ERROR_TEXT = {
      forbidden: '没有权限执行这个操作。',
      busy: '上一项操作还没结束，请稍后再试。',
      invalid_request: '配置格式不正确，请检查后重试。',
      operation_failed: '本机记忆服务执行失败，请查看插件日志。',
      provider_and_model_required: '启用 LLM 需要同时填写 provider 和模型。',
      provider_or_base_url_required: '启用 LLM 需要 provider，或填写直连 Base URL。',
      unsupported_source: '来源不在允许列表内。',
    };

    /** One sidebar glyph; the shell passes its requested square edge. */
    function MemoryIcon(props) {
      const size = props && props.size ? props.size : 18;
      const active = Boolean(props && props.active);
      return h('svg', {
        width: size, height: size, viewBox: '0 0 24 24', fill: 'none',
        'aria-hidden': 'true', focusable: 'false',
      },
      h('path', {
        d: 'M12 3c4.4 0 8 2.2 8 5v8c0 2.8-3.6 5-8 5s-8-2.2-8-5V8c0-2.8 3.6-5 8-5Z',
        stroke: active ? ACCENT : 'currentColor', strokeWidth: 1.6,
      }),
      h('path', { d: 'M4 8c0 2.8 3.6 5 8 5s8-2.2 8-5', stroke: active ? ACCENT : 'currentColor', strokeWidth: 1.6 }),
      h('path', { d: 'M4 12.5c0 2.8 3.6 5 8 5s8-2.2 8-5', stroke: active ? ACCENT : 'currentColor', strokeWidth: 1.6, opacity: .55 }));
    }

    function delay(ms) {
      return new Promise(resolve => setTimeout(resolve, ms));
    }

    function fmtTime(value) {
      if (!value) return '无';
      const text = String(value);
      return text.length >= 16 ? text.slice(0, 16).replace('T', ' ') : text;
    }

    function pct(part, total) {
      if (!total) return '0%';
      return Math.round((part / total) * 100) + '%';
    }

    function summarize(status) {
      if (!status) return '状态尚未读取。';
      const mail = status.outlook && status.outlook.enabled
        ? status.outlook.folders + ' 个已授权文件夹'
        : '未授权';
      return '结论记忆 ' + status.active + ' 条 / 候选 ' + status.candidates
        + ' 条；证据 ' + status.evidence + ' 条；向量覆盖 ' + status.embedded_active + '/' + status.active
        + '（' + pct(status.embedded_active, status.active) + '）；邮件 ' + mail
        + '；上次成功同步 ' + fmtTime(status.last_success_at)
        + (status.llm && status.llm.enabled ? '；LLM 已启用' : '；LLM 未启用') + '。';
    }

    function buildIncrementalPrompt() {
      return [
        '【本地记忆 · 增量消化】',
        '',
        '直接执行，不要提问，不要修改来源、授权或模型配置。',
        '1. 调用 sync_now(include_outlook=true)。',
        '2. 如果返回 busy，按 retry_after_ms 等待后重试一次；仍然 busy 就停止并说明。',
        '3. 只回报统计：各来源 files/parsed/skipped/errors，邮件 new/seen/errors，向量 count/new，图谱变化，vector_index_ready。',
        '4. 没有变化就明确说「无变化」。',
        '5. 如果 Outlook 未授权，include_outlook=true 会返回 not_configured，这是预期结果，照实报告后继续。',
        '6. 不要创建或修改定时任务，不要删除任何记忆或证据。',
      ].join('\n');
    }

    function buildInitializePrompt(status) {
      const mail = status && status.outlook && status.outlook.enabled
        ? '已授权 ' + status.outlook.folders + ' 个文件夹'
        : '未授权（只能由我在本机用 outlook select 授权，你不能新增文件夹）';
      const llm = status && status.llm && status.llm.enabled
        ? '已启用（' + (status.llm.provider || '直连') + ' / ' + (status.llm.model || '未填模型') + '）'
        : '未启用';
      return [
        '【本地记忆 · 初始化消化】',
        '',
        '请按下面的访谈流程执行，不要跳步。',
        '',
        '当前只读快照：' + summarize(status),
        '邮件授权：' + mail + '。',
        'LLM 抽取：' + llm + '。',
        '',
        '第一步：先向我提问，一次把四组问题都列出来，编号作答',
        '1. 这次要消化哪些来源？',
        '   A. 只消化 DSH 会话（推荐，最快）',
        '   B. DSH 会话 + Outlook 邮件',
        '   C. DSH 会话 + Outlook 邮件 + 本机文档目录',
        '2. Outlook 从哪个时间点开始回填？',
        '   A. 只扫最近 3 天（不建历史）',
        '   B. 从 2026-01-01 开始',
        '   C. 从 2025-12-18 开始（CAC 首次上线）',
        '   D. 自定义日期（请直接给 YYYY-MM-DD）',
        '   注意：回填起点只能用本机命令行设置，而且每个文件夹每次同步只向历史推进 1 天，需要多次增量才能跑完。',
        '3. 要不要启用 LLM 抽取？',
        '   A. 不启用，只跑规则与向量',
        '   B. 启用，只允许 DSH 会话外发（推荐）',
        '4. 要不要创建每日自动增量任务？',
        '   A. 要，每天 09:00',
        '   B. 不要',
        '',
        '回复示例：1A 2A 3B 4A。补充说明可以直接写在后面。确认后回复「开始」。',
        '',
        '第二步：收到「开始」后，按顺序执行并逐项回报',
        '1. 用 configure_sources 设置来源；Outlook 访问用 outlook_access=true，且只能使用本机已选定的文件夹。',
        '2. 如果选了回填起点，不要假装你能改配置；按我的选择输出一条可复制的本机命令：',
        '   只扫最近 3 天：& $python -I -S -B $pluginRuntime outlook select --folder "<精确文件夹路径>" --recent-only',
        '   指定起点：& $python -I -S -B $pluginRuntime outlook select --folder "<精确文件夹路径>" --history-from "<ISO 时间>"',
        '3. 需要 LLM 时，先调用 configure_llm(enabled=true, provider=..., model=..., allowed_sources=["dsh"])；provider/model 用我确认的值，或先问我。',
        '4. 调用一次 sync_now(include_outlook=<是否需要邮件>)。如果返回 busy，按 retry_after_ms 等待后重试一次；仍然 busy 就停下说明。',
        '5. 需要定时任务时，用 schedule_create 创建每日 09:00 的任务，prompt 使用下面这段「增量消化」原文。',
        '6. 最后给确认清单：来源、Outlook 起点、台账/证据/向量数量、邮件新增、失败项。任何失败都如实说明，不要编造数字。',
        '',
        '增量消化指令（创建定时任务时原样使用）：',
        buildIncrementalPrompt(),
      ].join('\n');
    }

    const S = {
      page: {
        height: '100%', overflowY: 'auto', background: 'var(--dsw-alias-bg-base, #fff)',
        color: TEXT, fontFamily: FONT, padding: '28px 32px 48px', boxSizing: 'border-box',
      },
      wrap: { maxWidth: 880, margin: '0 auto' },
      h1: { margin: 0, fontSize: 22, fontWeight: 600, letterSpacing: '-.01em' },
      sub: { margin: '6px 0 0', fontSize: 13, color: MUTED },
      section: { marginTop: 28 },
      sectionHead: { display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 12, marginBottom: 12 },
      h2: { margin: 0, fontSize: 15, fontWeight: 600 },
      hint: { fontSize: 12, color: FAINT },
      grid: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 10 },
      card: { background: CARD, border: '1px solid ' + LINE, borderRadius: 10, padding: '12px 14px' },
      cardLabel: { fontSize: 12, color: MUTED, marginBottom: 6 },
      cardValue: { fontSize: 20, fontWeight: 600, lineHeight: 1.2 },
      cardHint: { fontSize: 11, color: FAINT, marginTop: 6 },
      form: { border: '1px solid ' + LINE, borderRadius: 12, padding: 16, background: CARD },
      row: { display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'flex-end', marginBottom: 12 },
      field: { display: 'flex', flexDirection: 'column', gap: 6, minWidth: 160, flex: '1 1 200px' },
      label: { fontSize: 12, color: MUTED },
      input: {
        height: 34, borderRadius: 8, border: '1px solid ' + LINE, background: 'var(--dsw-alias-bg-base, #fff)',
        color: TEXT, padding: '0 10px', fontSize: 13, fontFamily: FONT, outline: 'none', width: '100%', boxSizing: 'border-box',
      },
      check: { display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, color: TEXT, cursor: 'pointer' },
      button: {
        height: 34, padding: '0 14px', borderRadius: 8, border: '1px solid ' + LINE,
        background: 'var(--dsw-alias-bg-base, #fff)', color: TEXT, fontSize: 13, fontFamily: FONT,
        cursor: 'pointer', whiteSpace: 'nowrap',
      },
      primary: {
        height: 36, padding: '0 18px', borderRadius: 8, border: '1px solid ' + ACCENT,
        background: ACCENT, color: '#fff', fontSize: 13, fontWeight: 600, fontFamily: FONT, cursor: 'pointer',
      },
      ghost: {
        height: 36, padding: '0 16px', borderRadius: 8, border: '1px solid ' + LINE,
        background: 'transparent', color: TEXT, fontSize: 13, fontWeight: 600, fontFamily: FONT, cursor: 'pointer',
      },
      big: { display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'center' },
      note: { fontSize: 12, color: MUTED, lineHeight: 1.7, margin: '10px 0 0' },
      banner: {
        marginTop: 14, borderRadius: 8, padding: '9px 12px', fontSize: 12,
        border: '1px solid ' + LINE, background: 'rgba(51,112,255,.06)', color: TEXT,
      },
      error: { borderColor: 'rgba(216,57,49,.35)', background: 'rgba(216,57,49,.07)', color: DANGER },
      divider: { height: 1, background: LINE, margin: '18px 0' },
      kbd: {
        fontFamily: 'ui-monospace, SFMono-Regular, Consolas, monospace', fontSize: 12,
        background: 'var(--dsw-alias-bg-layer-1, rgba(31,35,41,.06))', borderRadius: 4, padding: '1px 5px',
      },
      details: { marginTop: 4 },
      summary: { fontSize: 12, color: MUTED, cursor: 'pointer', userSelect: 'none' },
    };

    function Card(props) {
      return h('div', { style: S.card },
        h('div', { style: S.cardLabel }, props.label),
        h('div', { style: { ...S.cardValue, color: props.tone || TEXT } }, props.value),
        props.hint ? h('div', { style: S.cardHint }, props.hint) : null);
    }

    function ErrorBanner(props) {
      if (!props.text) return null;
      return h('div', { style: { ...S.banner, ...S.error } }, props.text);
    }

    function LlmForm(props) {
      const initial = props.initial;
      const [form, setForm] = useState(initial);
      const [showDirect, setShowDirect] = useState(Boolean(initial.base_url));
      const [busy, setBusy] = useState(false);
      const [message, setMessage] = useState('');

      useEffect(() => {
        setForm(initial);
        if (initial.base_url) setShowDirect(true);
      }, [initial]);

      const set = (key, value) => setForm(current => ({ ...current, [key]: value }));
      const provider = props.providers.find(item => item.id === form.provider);
      const models = provider ? provider.models : [];

      const save = async () => {
        if (form.enabled && !form.model.trim()) {
          setMessage('启用前请填写模型名。');
          return;
        }
        if (form.enabled && !form.provider.trim() && !form.base_url.trim()) {
          setMessage('启用前请填写 DSH provider，或填写直连 Base URL。');
          return;
        }
        if (form.threshold === '' || !Number.isFinite(Number(form.threshold))) {
          setMessage('自动晋级阈值需要 0–1 之间的数字。');
          return;
        }
        setBusy(true);
        setMessage('');
        try {
          await props.onSave({
            enabled: form.enabled,
            provider: form.provider.trim(),
            model: form.model.trim(),
            base_url: form.base_url.trim(),
            allowed_sources: form.allowDsh ? ['dsh'] : [],
            threshold: Number(form.threshold),
            ...(form.apiKey.trim() ? { api_key: form.apiKey.trim() } : {}),
          });
          setForm(current => ({ ...current, apiKey: '' }));
          setMessage('已保存。');
        } catch (error) {
          setMessage(error && error.message ? error.message : '保存失败。');
        } finally {
          setBusy(false);
        }
      };

      return h('div', { style: S.form },
        h('label', { style: { ...S.check, marginBottom: 14 } },
          h('input', {
            type: 'checkbox', checked: form.enabled,
            onChange: event => set('enabled', event.target.checked),
          }),
          '启用 LLM 抽取（同步时用模型抽结论、实体和关系）'),

        h('div', { style: S.row },
          h('label', { style: S.field },
            h('span', { style: S.label }, 'DSH provider'),
            h('input', {
              style: S.input, list: 'aimem-provider-list', value: form.provider,
              placeholder: '如 openrouter / zai-coding-cn / dnova',
              onChange: event => set('provider', event.target.value),
            })),
          h('label', { style: S.field },
            h('span', { style: S.label }, '模型'),
            h('input', {
              style: S.input, list: 'aimem-model-list', value: form.model,
              placeholder: '如 deepseek-chat',
              onChange: event => set('model', event.target.value),
            }))),

        models.length ? h('div', { style: { ...S.hint, marginTop: -4, marginBottom: 10 } },
          '该 provider 在 DSH 配置里的模型：' + models.join(' / ')) : null,

        h('div', { style: S.row },
          h('label', { style: S.field },
            h('span', { style: S.label }, '自动晋级阈值（0–1）'),
            h('input', {
              style: S.input, type: 'number', min: 0, max: 1, step: 0.05, value: form.threshold,
              onChange: event => set('threshold', event.target.value),
            })),
          h('label', { style: { ...S.check, flex: '1 1 240px', paddingBottom: 8 } },
            h('input', {
              type: 'checkbox', checked: form.allowDsh,
              onChange: event => set('allowDsh', event.target.checked),
            }),
            '只允许 DSH 会话外发（推荐）')),
        form.allowDsh ? null : h('div', {
          style: { ...S.hint, marginTop: -6, marginBottom: 10 },
        }, '未勾选 = 不允许任何来源外发，LLM 抽取不会调用模型。'),

        h('details', {
          style: S.details, open: showDirect,
          onToggle: event => setShowDirect(event.currentTarget.open),
        },
        h('summary', { style: S.summary }, '高级：直连 OpenAI 兼容端点（provider 解析不到时用）'),
        h('div', { style: { ...S.row, marginTop: 10 } },
          h('label', { style: S.field },
            h('span', { style: S.label }, 'Base URL'),
            h('input', {
              style: S.input, value: form.base_url, placeholder: 'https://…/v1',
              onChange: event => set('base_url', event.target.value),
            })),
          h('label', { style: S.field },
            h('span', { style: S.label }, form.has_api_key ? 'API Key（已保存，留空保持不变）' : 'API Key'),
            h('input', {
              style: S.input, type: 'password', value: form.apiKey, autoComplete: 'off',
              placeholder: form.has_api_key ? '••••••••' : 'sk-…',
              onChange: event => set('apiKey', event.target.value),
            }))),
        h('p', { style: S.note },
          '密钥只写在本机 aimem 配置里，不返回给界面、不进对话。provider 能解析时优先用 DSH 注册表的地址与密钥。')),

        h('div', { style: { ...S.row, marginTop: 14, marginBottom: 0 } },
          h('button', {
            style: { ...S.primary, opacity: busy ? .6 : 1, cursor: busy ? 'default' : 'pointer' },
            disabled: busy, onClick: save,
          }, busy ? '保存中…' : '保存配置'),
          message ? h('span', { style: { fontSize: 12, color: message.startsWith('已保存') ? MUTED : DANGER } }, message) : null),

        h('datalist', { id: 'aimem-provider-list' },
          props.providers.map(item => h('option', { key: item.id, value: item.id }))),
        h('datalist', { id: 'aimem-model-list' },
          models.map(name => h('option', { key: name, value: name }))));
    }

    function MemoryPanel(props) {
      const api = props.api;
      const [status, setStatus] = useState(null);
      const [error, setError] = useState('');
      const [loading, setLoading] = useState(true);
      const [digestBusy, setDigestBusy] = useState('');
      const [notice, setNotice] = useState('');
      const digestGuard = useRef('');

      const refresh = useCallback(async () => {
        setLoading(true);
        setError('');
        try {
          setStatus(await api.status());
        } catch (reason) {
          setError(reason && reason.message ? reason.message : '读取本地记忆状态失败。');
        } finally {
          setLoading(false);
        }
      }, [api]);

      useEffect(() => { refresh(); }, [refresh]);

      const saveLlm = useCallback(async payload => {
        const next = await api.saveLlm(payload);
        setStatus(current => current ? { ...current, llm: { ...current.llm, ...next } } : current);
      }, [api]);

      const start = useCallback(async kind => {
        if (digestGuard.current) return;
        digestGuard.current = kind;
        setDigestBusy(kind);
        setNotice('');
        setError('');
        try {
          const result = await api.startDigest(kind, status);
          setNotice(result.message);
        } catch (reason) {
          setError(reason && reason.message ? reason.message : '无法打开新对话。');
        } finally {
          digestGuard.current = '';
          setDigestBusy('');
        }
      }, [api, status]);

      const llm = status && status.llm ? status.llm : {
        enabled: false, provider: '', model: '', base_url: '', has_api_key: false,
        allowed_sources: [], threshold: 0,
      };
      const providers = status && Array.isArray(status.providers) ? status.providers : [];
      const initial = useMemo(() => ({
        enabled: Boolean(llm.enabled),
        provider: llm.provider || '',
        model: llm.model || '',
        base_url: llm.base_url || '',
        has_api_key: Boolean(llm.has_api_key),
        allowDsh: Array.isArray(llm.allowed_sources) && llm.allowed_sources.indexOf('dsh') >= 0,
        threshold: String(typeof llm.threshold === 'number' ? llm.threshold : 0),
        apiKey: '',
      }), [llm.enabled, llm.provider, llm.model, llm.base_url, llm.has_api_key,
        JSON.stringify(llm.allowed_sources), llm.threshold]);

      if (loading && !status) {
        return h('div', { style: S.page }, h('div', { style: S.wrap },
          h('h1', { style: S.h1 }, '本地记忆'),
          h('p', { style: S.sub }, '正在读取本机台账…')));
      }

      return h('div', { style: S.page },
        h('div', { style: S.wrap },
          h('div', { style: S.sectionHead },
            h('div', null,
              h('h1', { style: S.h1 }, '本地记忆'),
              h('p', { style: S.sub }, '本机台账、证据与向量；LLM 只在你允许的来源上抽取。')),
            h('button', { style: S.button, onClick: refresh, disabled: loading }, loading ? '刷新中…' : '刷新')),

          error ? h(ErrorBanner, { text: error }) : null,
          notice ? h('div', { style: S.banner }, notice) : null,

          h('section', { style: S.section },
            h('div', { style: S.sectionHead },
              h('h2', { style: S.h2 }, '状态'),
              h('span', { style: S.hint }, status && status.home ? status.home : '')),
            h('div', { style: S.grid },
              h(Card, { label: '结论记忆', value: status ? status.active : '—', hint: '已生效，可被召回' }),
              h(Card, { label: '候选', value: status ? status.candidates : '—', hint: '等待晋级或被否决' }),
              h(Card, { label: '证据', value: status ? status.evidence : '—', hint: '原文摘录条数' }),
              h(Card, {
                label: '向量覆盖', value: status ? status.embedded_active + '/' + status.active : '—',
                hint: status ? pct(status.embedded_active, status.active) + '（本地 BGE）' : '',
              }),
              h(Card, {
                label: '邮件授权', value: status && status.outlook && status.outlook.enabled ? '已授权' : '未授权',
                hint: status && status.outlook && status.outlook.enabled
                  ? status.outlook.folders + ' 个文件夹'
                  : '本机 outlook select 后才能同步',
              }),
              h(Card, {
                label: '待裁决冲突', value: status ? status.conflicts : '—',
                tone: status && status.conflicts ? DANGER : TEXT, hint: '并列保留，不自动裁决',
              })),
            h('p', { style: S.note },
              '上次成功同步：' + (status ? fmtTime(status.last_success_at) : '—')
              + (status && status.last_error ? '；最近错误：' + status.last_error : '')
              + '。回填起点：' + (status && status.outlook && status.outlook.history_from
                ? status.outlook.history_from : '未设置（只扫最近 ' + (status ? status.sync_days : 3) + ' 天）') + '。')),

          h('section', { style: S.section },
            h('div', { style: S.sectionHead },
              h('h2', { style: S.h2 }, 'LLM 消化'),
              h('span', { style: S.hint }, '留空即关闭；关闭时只跑规则与本地向量')),
            status ? h(LlmForm, { initial, providers, onSave: saveLlm }) : null),

          h('section', { style: S.section },
            h('div', { style: S.sectionHead },
              h('h2', { style: S.h2 }, '消化'),
              h('span', { style: S.hint }, '点击后打开新对话，指令已填进输入框，确认后按 Enter 发送')),
            h('div', { style: S.big },
              h('button', {
                style: { ...S.primary, opacity: digestBusy ? .6 : 1 },
                disabled: Boolean(digestBusy),
                onClick: () => start('initialize'),
              }, digestBusy === 'initialize' ? '正在打开…' : '初始化消化'),
              h('button', {
                style: { ...S.ghost, opacity: digestBusy ? .6 : 1 },
                disabled: Boolean(digestBusy),
                onClick: () => start('incremental'),
              }, digestBusy === 'incremental' ? '正在打开…' : '增量消化')),
            h('p', { style: S.note },
              '初始化 = 访谈：先问来源、Outlook 起点、是否启用 LLM、是否建每日任务，你回复编号后再执行一次完整消化。'
              + '增量 = 执行：不提问，直接 sync_now(include_outlook=true) 并只回报统计；这段指令也可以直接用作定时任务的 prompt。'),
            h('p', { style: S.note },
              '两个按钮都只是把指令填进新对话的输入框，不会替你发送；发送前可以改。')),

          h('div', { style: S.divider }),
          h('p', { style: S.note },
            '聊天里仍然可以直接说「记住…」「上次说好的…」，或输入 ',
            h('span', { style: S.kbd }, MARK), ' 作为显式召回入口。'),
        ));
    }

    return {
      name: 'aimem',
      inject: ['inputTriggers', 'connection', 'slots', 'locale', 'uiWorkspace'],
      apply(ctx) {
        const candidate = { name: 'aimem', label: MARK, description: 'Search personal memory' };
        ctx.effect(() => ctx.inputTriggers.registerSource({
          trigger: '@',
          name: 'aimem-memory',
          order: 1,
          showGroupTitle: false,
          async candidates(_session, { query, quoted, drilled, signal }) {
            if (signal.aborted || quoted || drilled || !query) return [];
            return 'aimem'.startsWith(query.toLowerCase()) ? [candidate] : [];
          },
          onPick({ candidate: picked, action }) {
            if (action !== 'pick' || picked.name !== 'aimem') return undefined;
            return { text: MARK + ' ' };
          },
        }), 'aimem: @ source');

        ctx.effect(() => ctx.locale.register(NS, {
          zh: { panel: '本地记忆' },
          en: { panel: 'Memory' },
        }), 'aimem: dictionaries');
        const t = ctx.locale.bind(NS);

        const call = async (request, signal) => {
          const reply = await ctx.connection.rpc.call('/api', 'aimem/admin', { args: { request } }, signal);
          if (!reply || reply.ok !== true) {
            const failure = reply && reply.error;
            const code = failure && (failure.code || failure.message);
            throw new Error(ERROR_TEXT[code] || (failure && failure.message) || '本地记忆服务不可用。');
          }
          const value = reply.value;
          if (!value || value.ok !== true) {
            const code = value && value.error;
            throw new Error(ERROR_TEXT[code] || (code ? String(code) : '本地记忆操作失败。'));
          }
          return value.result;
        };

        const api = {
          status: () => call({ action: 'status' }),
          saveLlm: async payload => {
            const result = await call({ action: 'saveLlm', payload });
            return result.llm;
          },
          startDigest: async (kind, status) => {
            const prompt = kind === 'initialize'
              ? buildInitializePrompt(status)
              : buildIncrementalPrompt();
            ctx.uiWorkspace.startSession(undefined, { prompt, whenDraftExists: 'replace' });
            return {
              message: kind === 'initialize'
                ? '已请求打开新对话并填入「初始化消化」指令；确认后按 Enter 发送。若没有跳转，请先确认当前工作区可用。'
                : '已请求打开新对话并填入「增量消化」指令；确认后按 Enter 发送。若没有跳转，请先确认当前工作区可用。',
            };
          },
        };

        ctx.effect(() => ctx.slots.inject('main', () => ctx.slots.register({
          name: 'main', key: 'aimem', locale: NS,
          inject: () => ({ api }),
        }, MemoryPanel)), 'aimem: main panel');

        ctx.effect(() => ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
          name: 'sidebar.panellist', id: 'aimem', order: 10, locale: NS,
          label: () => t('panel'),
        }, MemoryIcon)), 'aimem: sidebar entry');
      },
    };
  },
});
