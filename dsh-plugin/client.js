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

    function mailProgress(run) {
      if (!run) return '';
      const parts = [({ ok: '成功', partial: '部分完成', failed: '失败' })[run.status] || '状态未知'];
      if (run.windows_total != null) parts.push('窗口 ' + run.windows_done + '/' + run.windows_total);
      if (run.folders_pending) parts.push('待续文件夹 ' + run.folders_pending);
      if (run.dense_windows) parts.push('密集窗口 ' + run.dense_windows);
      if (run.excluded) parts.push('已排除 ' + run.excluded);
      if (run.errors) parts.push('错误 ' + run.errors);
      return parts.join('，');
    }

    function MailJob({ job, control }) {
      const active = ['queued', 'running'].includes(job.state);
      const canResume = ['paused', 'blocked'].includes(job.state);
      const labels = { queued: '等待自动处理', running: '处理中', completed: '已完成',
        paused: '已暂停', cancelled: '已取消', blocked: '进度停滞，请检查 Outlook 后继续',
        invalidated: '授权或目录发生变化，请重新设置' };
      return h('div', { style: S.note, role: 'status' },
        h('strong', null, '邮件初始化 · ' + labels[job.state]),
        ' · 已处理 ' + job.rounds + ' 轮 · 新增 ' + job.new + ' 封',
        active || canResume ? h('div', null,
          '剩余 ' + job.pending + ' 个文件夹。暂停或取消在当前扫描窗口结束后生效，已导入内容保留。',
          h('button', { style: S.ghost, onClick: () => control(active ? 'pause' : 'resume') }, active ? '暂停' : '继续'),
          h('button', { style: S.ghost, onClick: () => control('cancel') }, '取消初始化')) : null);
    }

    function MailRunSummary({ run }) {
      const [open, toggle] = useState(false);
      const failures = Array.isArray(run.failures) ? run.failures.slice(0, 5) : [];
      const days = Object.values(run.remaining_days || {}).map(Number).filter(Number.isFinite);
      const pending = Math.max(0, ...days);
      return h('div', { style: { marginTop: 10, fontSize: 12, color: MUTED } },
        h('strong', { style: { color: TEXT } }, '最近邮件同步 · ' + mailProgress(run)),
        run.finished_at ? h('div', null, fmtTime(run.finished_at)) : null,
        h('div', null, '新增 ' + (run.new || 0) + ' 封',
          pending ? '，进度最慢的文件夹剩余约 ' + pending.toFixed(1) + ' 天历史' : '',
          run.error_type ? '，' + run.error_type : ''),
        failures.length ? h('button', { style: S.ghost, onClick: () => toggle(!open), 'aria-expanded': open },
          (open ? '收起' : '展开') + '失败明细') : null,
        open ? h('ul', null, failures.map((failure, i) =>
          h('li', { key: i }, String(failure.kind || '') + ' ' + String(failure.error || '').slice(0, 160)))) : null);
    }

    function mailRange(status) {
      const mail = status?.outlook;
      if (!mail?.enabled) return '未授权';
      if (mail.folder_plans) return '按文件夹分别设置';
      const plan = mail.history;
      if (plan?.mode === 'recent_days') return '近 ' + plan.days + ' 天';
      if (plan?.mode === 'interval') return plan.from + ' 至 ' + plan.to + '（不含）';
      if (plan?.mode === 'all') return plan?.from ? '全部历史（自 ' + plan.from + ' 起）' : '全部历史';
      if (plan?.from || mail.history_from) return '自 ' + (plan?.from || mail.history_from) + ' 起';
      return '近 ' + status.sync_days + ' 天';
    }

    function ScopeBox({ status }) {
      const llm = (status && status.llm) || {};
      const sources = Array.isArray(status && status.sources)
        ? (status.sources.length ? status.sources.join('、') : '未选会话来源')
        : 'DSH 会话（默认）';
      const mail = status && status.outlook;
      const mailText = !mail || !mail.enabled
        ? '未授权'
        : mailRange(status) + (mail.selected_folders != null
          ? '（已选 ' + mail.selected_folders + ' 个文件夹）'
          : mail.folders ? '（已授权 ' + mail.folders + ' 个文件夹）' : '');
      const outboundList = Array.isArray(llm.allowed_sources) ? llm.allowed_sources : [];
      const incremental = llm.incremental_ai === true
        ? '自动 AI 总结'
        : llm.incremental_ai === false
          ? '仅本地处理'
          : (llm.enabled && outboundList.length ? '跟随模型与外发授权（未单独关闭）' : '未单独设置（按模型与外发授权决定）');
      const historyBoundary = llm.summary_since && llm.summary_since !== 'initial'
        ? fmtTime(llm.summary_since) : '尚未设置';
      const outbound = outboundList.length ? outboundList.join('、') : '未授权（不外发）';
      return h('div', {
        style: {
          marginTop: 12, padding: '10px 12px', borderRadius: 8,
          border: '1px solid ' + LINE, background: CARD, fontSize: 12, color: MUTED, lineHeight: 1.7,
        },
      },
        h('div', { style: { fontWeight: 600, color: TEXT, marginBottom: 4 } }, '当前记忆范围（只读，在「设置记忆」中调整）'),
        h('div', null, '采集来源：' + sources + ' · 邮件范围：' + mailText),
        h('div', null, '新增对话：' + incremental + ' · 历史分界：' + historyBoundary + ' · 外发授权：' + outbound));
    }

    function buildIncrementalPrompt() {
      return [
        '请按已保存的设置立即同步一次新增对话。除非我明确点名邮件，否则跳过 Outlook。',
        '只报告新增、跳过和失败情况，没变化就说无变化。不要改配置、授权或日程。',
      ].join('\n');
    }

    function buildInitializePrompt() {
      return [
        '请帮我设置本地记忆。先读取现有选择，一次只问一个问题，最后列出范围和实际可用的能力，等我确认后再保存并同步。取消就不改。',
        '1. 希望记住哪些内容？可多选。首次默认 DSH，也列出检测到的其他 AI 助手和可选的 Outlook。',
        '仅当我选邮件，先问「现在用经典 Outlook 选择文件夹授权，还是先跳过？」已有授权也可沿用。仅新授权时问「要选几个文件夹？1 个、3 个、5 个或自定义（1–20 个）」。说明每次弹窗选一个，最后一次性确认替换原授权。最终确认后只调用一次 setup_memory，把数量传入 mail.pick_count。取消或打不开时问是否跳过邮件继续，不自动重试。',
        '说明本次邮件初始化会在 DSH 运行时自动分批完成，可暂停或取消，不会定期收信。确认后传 mail.background=true，所有筛选都放在 mail 内。排队后不再要求我说继续。选邮件后再问时间（近 90 天、近 365 天、全部或自定义）以及还要排除什么。默认排除验证码、营销、系统提醒、Jira / Confluence 流程和订阅通知、审批提醒及自动报表。可调整，或按发件人和主题关键词排除，尽量保留人工讨论和决策。',
        '2. 本次是否用 AI 总结历史对话？说明可能的用量，不用也能在本地检索。',
        '3. 今后新增对话是否自动用 AI 总结？单独确认，不沿用上一个答案。',
        '只读模型状态。未就绪或未授权时说明仅本地处理，提示我自行去面板设置。不要更改模型、开关、外发授权或日程。邮件不参与 AI 总结。按实际回执说明结果和剩余进度。',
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
      modelRow: {
        display: 'flex', flexDirection: 'column', gap: 6, padding: '10px 12px',
        borderRadius: 8, border: '1px solid ' + LINE,
        background: 'var(--dsw-alias-bg-base, #fff)',
      },
      modelValue: {
        fontFamily: 'ui-monospace, SFMono-Regular, Consolas, monospace', fontSize: 13,
        fontWeight: 600, color: TEXT, wordBreak: 'break-all',
      },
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

    const FOLLOW = 'follow';

    function routeKey(provider, model) {
      return provider + '|' + model;
    }

    function splitRoute(key) {
      if (!key || key === FOLLOW) return null;
      const index = key.indexOf('|');
      if (index <= 0 || index === key.length - 1) return null;
      return { provider: key.slice(0, index), model: key.slice(index + 1) };
    }

    function LlmForm(props) {
      const initial = props.initial;
      const [form, setForm] = useState(initial);
      const [busy, setBusy] = useState(false);
      const [message, setMessage] = useState('');
      const catalog = props.catalog || { state: 'loading', providers: [] };

      useEffect(() => { setForm(initial); }, [initial]);

      const set = (key, value) => setForm(current => ({ ...current, [key]: value }));

      const save = async () => {
        setBusy(true);
        setMessage('');
        try {
          await props.onSave({
            enabled: form.enabled,
            model: splitRoute(form.modelKey),
          });
          setMessage('已保存。');
        } catch (error) {
          setMessage(error && error.message ? error.message : '保存失败。');
        } finally {
          setBusy(false);
        }
      };

      const groups = catalog.providers || [];
      const known = groups.some(provider => (provider.models || [])
        .some(model => routeKey(provider.id, model.id) === form.modelKey));
      const orphan = form.modelKey !== FOLLOW && !known;
      const catalogHint = catalog.state === 'error'
        ? '模型目录读取失败（' + (catalog.error || 'unknown') + '）；仍然可以保存「跟随 DSH」。'
        : catalog.available === false
          ? '当前宿主没有可读的模型目录（' + (catalog.error || 'no_llm_service') + '）：消化会如实降级，规则与本地向量照常。'
          : '跟随 DSH 或固定一个模型。发送前在本机脱敏，仍可能漏检。';

      return h('div', { style: S.form },
        h('label', { style: { ...S.check, margin: '0 0 6px' } },
          h('input', {
            type: 'checkbox', checked: form.enabled,
            onChange: event => set('enabled', event.target.checked),
          }),
          '启用 LLM 消化'),
        h('div', { style: { ...S.hint, marginBottom: 14 } },
          '开启后，同步时会自动提炼关键决定与偏好（仅处理已授权来源）。'),

        h('div', { style: S.field },
          h('span', { style: S.label }, '消化模型'),
          h('div', { style: { display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' } },
            h('select', {
              style: { ...S.input, flex: '1 1 260px', cursor: 'pointer' },
              value: form.modelKey,
              onChange: event => set('modelKey', event.target.value),
            },
              h('option', { value: FOLLOW },
                '跟随 DSH 当前模型' + (form.defaultLabel ? '（' + form.defaultLabel + '）' : '')),
              groups.map(provider => h('optgroup', {
                key: provider.id,
                label: provider.name && provider.name !== provider.id
                  ? provider.name + '（' + provider.id + '）' : provider.id,
              },
                (provider.models || []).map(model => h('option', {
                  key: routeKey(provider.id, model.id), value: routeKey(provider.id, model.id),
                }, model.name && model.name !== model.id
                  ? model.name + '（' + model.id + '）' : model.id)),
                provider.error ? h('option', { value: '', disabled: true },
                  '这个 provider 的目录读不到（' + provider.error + '）') : null)),
              orphan ? h('option', { value: form.modelKey },
                (form.modelLabel || form.modelKey) + '（不在当前列表）') : null),
            h('button', {
              style: { ...S.button, opacity: catalog.state === 'loading' ? .6 : 1 },
              disabled: catalog.state === 'loading',
              onClick: props.onRefreshModels,
            }, catalog.state === 'loading' ? '读取中…' : '刷新列表')),
          h('span', { style: S.hint }, catalogHint)),

        initial.allowedSources.length ? null : h('div', {
          style: { ...S.hint, marginTop: 10 },
        }, '当前未授权外发来源，不会调用模型。'),

        h('div', { style: { ...S.row, marginTop: 14, marginBottom: 0 } },
          h('button', {
            style: { ...S.primary, opacity: busy ? .6 : 1, cursor: busy ? 'default' : 'pointer' },
            disabled: busy, onClick: save,
          }, busy ? '保存中…' : '保存配置'),
          message ? h('span', { style: { fontSize: 12, color: message.startsWith('已保存') ? MUTED : DANGER } }, message) : null));
    }

    function MemoryPanel(props) {
      const api = props.api;
      const [status, setStatus] = useState(null);
      const [error, setError] = useState('');
      const [loading, setLoading] = useState(true);
      const [digestBusy, setDigestBusy] = useState('');
      const [notice, setNotice] = useState('');
      const [catalog, setCatalog] = useState({ state: 'loading', providers: [], available: true, error: '' });
      const digestGuard = useRef('');

      const loadCatalog = useCallback(async refreshNow => {
        if (typeof api.models !== 'function') {
          setCatalog({ state: 'error', providers: [], available: false, error: 'unsupported' });
          return;
        }
        setCatalog(current => ({ ...current, state: 'loading', error: '' }));
        try {
          const snapshot = await api.models(refreshNow ? { refresh: true } : undefined);
          setCatalog({
            state: 'ready',
            providers: Array.isArray(snapshot.providers) ? snapshot.providers : [],
            available: snapshot.available !== false,
            error: snapshot.reason || '',
            selection: snapshot.selection || null,
          });
        } catch (reason) {
          setCatalog({
            state: 'error', providers: [], available: false,
            error: reason && reason.message ? reason.message : 'unavailable',
          });
        }
      }, [api]);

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
        await loadCatalog(false);
      }, [api, loadCatalog]);

      useEffect(() => { refresh(); }, [refresh]);

      const job = status?.initialization;
      useEffect(() => {
        if (!['queued', 'running'].includes(job?.state)) return;
        let disposed = false;
        const timer = setInterval(async () => {
          try {
            const next = await api.status();
            if (!disposed) setStatus(next);
          } catch { /* Retry a busy local admin service on the next tick. */ }
        }, 10000);
        return () => { disposed = true; clearInterval(timer); };
      }, [api, job?.id, job?.state]);
      const control = async command => {
        try {
          const next = await api.mailJob({ id: job.id, command });
          setStatus(current => ({ ...current, initialization: next.initialization }));
        } catch { setError('任务状态已变化或服务繁忙，请刷新后重试。'); }
      };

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
        enabled: false, allowed_sources: [],
        model: { provider: '', model: '', label: '', source: 'dsh' },
        default: { provider: '', model: '', label: '' },
        bridge: { available: false, reason: 'not_injected' },
      };
      const model = llm.model || {};
      const fallback = llm.default || {};
      const initial = useMemo(() => ({
        enabled: Boolean(llm.enabled),
        allowedSources: Array.isArray(llm.allowed_sources) ? llm.allowed_sources : [],
        modelKey: model.source === 'configured' && model.provider && model.model
          ? routeKey(model.provider, model.model) : FOLLOW,
        modelLabel: model.label || '',
        defaultLabel: fallback.label || '',
      }), [llm.enabled, JSON.stringify(llm.allowed_sources),
        model.provider, model.model, model.label, model.source, fallback.label]);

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
              h('p', { style: S.sub }, '记住长期偏好，按话题找回过去的决定和原文。')),
            h('button', { style: S.button, onClick: refresh, disabled: loading }, loading ? '刷新中…' : '刷新')),

          error ? h(ErrorBanner, { text: error }) : null,
          notice ? h('div', { style: S.banner }, notice) : null,
          status && status.stale_runtime ? h('div', {
            style: { ...S.banner, borderLeft: '3px solid ' + DANGER, color: DANGER }, role: 'alert',
          }, '插件代码在本进程启动后被修改，当前服务仍在运行旧代码（指纹 '
            + (status.code_fingerprint || '?') + ' ≠ 磁盘 ' + (status.disk_fingerprint || '?')
            + '）。请重启 aimem 插件或 DSH 使新代码生效；重启前同步结果可能不符合最新配置。') : null,

          h('section', { style: S.section },
            h('div', { style: S.sectionHead },
              h('h2', { style: S.h2 }, '状态'),
              h('span', { style: S.hint }, status && status.home ? status.home : '')),
            h('details', null,
              h('summary', { style: { ...S.hint, cursor: 'pointer' } },
                status ? '已记住 ' + status.active + ' 条 · 查看证据、向量与邮件授权' : '状态详情'),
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
                  : '点「设置记忆」选择 Outlook 授权',
              }),
              h(Card, {
                label: '待裁决冲突', value: status ? status.conflicts : '—',
                tone: status && status.conflicts ? DANGER : TEXT, hint: '并列保留，不自动裁决',
              }))),
            h('p', { style: S.note },
              '上次成功同步：' + (status ? fmtTime(status.last_success_at) : '—')
              + (status && status.last_error ? '；最近错误：' + status.last_error : '')
              + '。邮件范围：' + mailRange(status) + '。'),
            status?.trigger ? h('div', { style: S.hint }, '最近同步来源 · ' +
              ({ manual: '手动', startup: '启动', idle: '空闲', setup: '设置记忆', initialization: '邮件初始化' })[status.trigger]) : null,
            status && status.outlook && status.outlook.last_run
              ? h(MailRunSummary, { run: status.outlook.last_run }) : null),

          h('section', { style: S.section },
            h('div', { style: S.sectionHead },
              h('h2', { style: S.h2 }, '记忆范围与同步'),
              h('span', { style: S.hint }, '点击后打开新对话，指令已填进输入框，确认后按 Enter 发送')),
            h('div', { style: S.big },
              h('button', {
                style: { ...S.primary, opacity: digestBusy ? .6 : 1 },
                disabled: Boolean(digestBusy),
                onClick: () => start('initialize'),
              }, digestBusy === 'initialize' ? '正在打开…' : '设置记忆'),
              h('button', {
                style: { ...S.ghost, opacity: digestBusy ? .6 : 1 },
                disabled: Boolean(digestBusy),
                onClick: () => start('incremental'),
              }, digestBusy === 'incremental' ? '正在打开…' : '立即同步')),
            h('p', { style: S.note },
              '空闲时自动同步新增对话。要授权邮件，请在「设置记忆」中选 Outlook。'),
            job ? h(MailJob, { job, control }) : null,
            status ? h(ScopeBox, { status }) : null,
          ),

          h('section', { style: S.section },
            h('div', { style: S.sectionHead },
              h('h2', { style: S.h2 }, 'LLM 消化'),
              h('span', { style: S.hint }, '模型来自 DSH 目录；关闭时只跑规则与本地向量')),
            status ? h(LlmForm, {
              initial, catalog,
              onRefreshModels: () => loadCatalog(true),
              onSave: saveLlm,
            }) : null),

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
          mailJob: payload => call({ action: 'mailJob', payload }),
          models: options => call({ action: 'models', ...options && options.refresh ? { refresh: true } : {} }),
          saveLlm: async payload => {
            const result = await call({ action: 'saveLlm', payload });
            return result.llm;
          },
          startDigest: async (kind, status) => {
            const prompt = kind === 'initialize'
              ? buildInitializePrompt()
              : buildIncrementalPrompt();
            ctx.uiWorkspace.startSession(undefined, { prompt, whenDraftExists: 'replace' });
            return {
              message: kind === 'initialize'
                ? '已请求打开新对话并填入「设置记忆」指令；确认后按 Enter 发送。若没有跳转，请先确认当前工作区可用。'
                : '已请求打开新对话并填入「立即同步」指令；确认后按 Enter 发送。若没有跳转，请先确认当前工作区可用。',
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
