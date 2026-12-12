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
      if (run.errors) parts.push('错误 ' + run.errors);
      return parts.join('，');
    }

    function MailRunSummary({ run }) {
      const [open, toggle] = useState(false);
      const failures = Array.isArray(run.failures) ? run.failures.slice(0, 5) : [];
      const days = Object.values(run.remaining_days || {}).map(Number).filter(Number.isFinite);
      const pending = Math.max(0, ...days);
      return h('div', { style: { marginTop: 10, fontSize: 12, color: MUTED } },
        h('strong', { style: { color: TEXT } }, '最近邮件同步 · ' + mailProgress(run)),
        h('div', null, '新增 ' + (run.new || 0) + ' 封',
          pending ? '，进度最慢的文件夹剩余约 ' + pending.toFixed(1) + ' 天历史' : '',
          run.error_type ? '，' + run.error_type : ''),
        failures.length ? h('button', { style: S.ghost, onClick: () => toggle(!open), 'aria-expanded': open },
          (open ? '收起' : '展开') + '失败明细') : null,
        open ? h('ul', null, failures.map((failure, i) =>
          h('li', { key: i }, String(failure.kind || '') + ' ' + String(failure.error || '').slice(0, 160)))) : null);
    }

    function summarize(status) {
      if (!status) return '状态尚未读取。';
      const mail = status.outlook && status.outlook.enabled
        ? status.outlook.folders + ' 个已授权文件夹'
        : '未授权';
      const run = status.outlook && status.outlook.last_run;
      const runText = run ? '；最近邮件同步 ' + mailProgress(run) : '';
      return '结论记忆 ' + status.active + ' 条 / 候选 ' + status.candidates
        + ' 条；证据 ' + status.evidence + ' 条；向量覆盖 ' + status.embedded_active + '/' + status.active
        + '（' + pct(status.embedded_active, status.active) + '）；邮件 ' + mail
        + '；上次成功同步 ' + fmtTime(status.last_success_at)
        + runText
        + (status.stale_runtime ? '；注意：插件代码已更新但服务仍在跑旧代码，需要重启' : '')
        + (status.llm && status.llm.enabled ? '；LLM 已启用' : '；LLM 未启用') + '。';
    }

    function routeLabel(provider, model) {
      if (provider && model) return provider + ' / ' + model;
      return model || provider || '';
    }

    function modelNote(llm) {
      const model = (llm && llm.model) || {};
      const label = routeLabel(model.provider, model.model);
      if (!label) return '模型：还没读到 DSH 的模型（可在「本地记忆」面板里选）。';
      if (model.source === 'configured') return '模型：已固定 ' + label + '。';
      return '模型：跟随 DSH 当前模型（' + label + '）。';
    }

    function buildIncrementalPrompt() {
      return [
        '请做一次本地记忆的增量消化，直接执行，不用问我。',
        '',
        '1. 调用 sync_now(include_outlook=true)；返回 busy 就按 retry_after_ms 等一次再重试，仍然 busy 就停下说明。',
        '2. 只报告这次真实发生的变化：各来源的新增/跳过/错误数、邮件新增/已见/错误、向量补齐数、图谱变化和耗时。',
        '   邮件回填按实际回执报告 windows_done/windows_total、caught_up 和 remaining_days。',
        '   status 里 stale_runtime=true 时提醒我重启插件（代码改了但服务还在跑旧代码）。',
        '3. 没有变化就直接说「无变化」。',
        '4. Outlook 未授权时仅跳过邮件，照实报告会话同步结果。',
        '5. 不要新建或修改定时任务，也不要修改来源、授权或模型配置，不要删除任何记忆或证据。',
      ].join('\n');
    }

    function buildInitializePrompt(status) {
      const mail = status && status.outlook && status.outlook.enabled
        ? '已授权（' + status.outlook.folders + ' 个文件夹）'
        : '未授权';
      const llm = status && status.llm && status.llm.enabled ? '已启用' : '未启用';
      return [
        '请帮我完成本地记忆的第一次消化：先看现状，只问我需要决定的事，然后一次跑完。',
        '',
        '当前状态：' + summarize(status),
        '邮件授权：' + mail + '。',
        'LLM 抽取：' + llm + '；' + modelNote(status && status.llm),
        '',
        '第一步，先问我这三件事，一次问完，我按编号回答；能从上面状态确定的就不用重复问：',
        '1. 这次消化哪些来源：只 DSH 会话，还是再加上 Outlook 邮件？',
        '2. Outlook 从什么时候开始回填：只扫最近几天，还是给我一个开始日期？',
        '   回填起点在本机配置的 email.history 里声明（absolute/interval/recent_days/all 四种模式）。',
        '   默认每文件夹每轮最多 40 个窗口，每窗口最长 33 天。',
        '   按 remaining_days 判断剩余进度，未完成时可再次运行增量。',
        '3. 要不要建一个每日增量任务？要的话几点跑；不要就跳过。',
        '',
        '第二步，收到回答后按顺序做，并逐项回报：',
        '1. 用 configure_sources 设好来源；Outlook 只能使用本机已授权的文件夹，你不能自己新增。',
        '2. 需要模型时调用 configure_llm(enabled=true, allowed_sources=["dsh"])；模型可以在「本地记忆」面板里选，也可以先用 list_models 看 DSH 提供哪些，再用 configure_llm(model="provider/model") 固定。不要传 base URL 或密钥。',
        '3. 调用 sync_now(include_outlook=...)：需要邮件就传 true，返回 busy 按 retry_after_ms 等一次再试。',
        '4. 需要定时任务就用 schedule_create，提示词用下面这段「增量消化」原文。',
        '5. 最后给我确认清单：来源、回填起点、台账/证据/向量数量、邮件新增、失败项；数字只写工具真实返回的，拿不到就说拿不到。',
        '',
        '增量消化指令：',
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
            ...(form.allowDsh === initial.allowDsh ? {} : { allow_dsh: form.allowDsh }),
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

        h('label', { style: { ...S.check, margin: '14px 0' } },
          h('input', {
            type: 'checkbox', checked: form.enabled,
            onChange: event => set('enabled', event.target.checked),
          }),
          '启用 LLM 消化'),

        h('div', { style: { ...S.hint, marginTop: -8, marginBottom: 10 } },
          '模型抽出的事实置信度 ≥0.9 会在同步收尾自动生效；更低的留在候选。'),

        h('label', { style: { ...S.check, margin: '0 0 8px' } },
          h('input', {
            type: 'checkbox', checked: form.allowDsh,
            onChange: event => set('allowDsh', event.target.checked),
          }),
          '允许将 DSH 会话发送给消化模型'),
        initial.others.length ? h('div', { style: S.hint },
          '其他已授权来源（保持不变） ' + initial.others.join('、')) : form.allowDsh ? null : h('div', {
          style: { ...S.hint, marginTop: -6, marginBottom: 10 },
        }, '尚未授权外发，不会调用模型。'),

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
        others: (llm.allowed_sources || []).filter(name => name !== 'dsh'),
        allowDsh: Array.isArray(llm.allowed_sources) && llm.allowed_sources.indexOf('dsh') >= 0,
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
                  : '需先在本机授权文件夹',
              }),
              h(Card, {
                label: '待裁决冲突', value: status ? status.conflicts : '—',
                tone: status && status.conflicts ? DANGER : TEXT, hint: '并列保留，不自动裁决',
              }))),
            h('p', { style: S.note },
              '上次成功同步：' + (status ? fmtTime(status.last_success_at) : '—')
              + (status && status.last_error ? '；最近错误：' + status.last_error : '')
              + '。回填起点：' + (status && status.outlook && status.outlook.history_from
                ? status.outlook.history_from : '未设置（只扫最近 ' + (status ? status.sync_days : 3) + ' 天）') + '。'),
            status && status.outlook && status.outlook.last_run
              ? h(MailRunSummary, { run: status.outlook.last_run }) : null),

          h('section', { style: S.section },
            h('div', { style: S.sectionHead },
              h('h2', { style: S.h2 }, 'LLM 消化'),
              h('span', { style: S.hint }, '模型来自 DSH 目录；关闭时只跑规则与本地向量')),
            status ? h(LlmForm, {
              initial, catalog,
              onRefreshModels: () => loadCatalog(true),
              onSave: saveLlm,
            }) : null),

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
              '首次使用选初始化。增量只同步已授权来源，未授权邮箱时跳过邮件。'),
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
          models: options => call({ action: 'models', ...options && options.refresh ? { refresh: true } : {} }),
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
