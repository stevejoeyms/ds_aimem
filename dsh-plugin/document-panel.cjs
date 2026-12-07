'use strict';

window.__ModuleLoader__.load({
  id: '@local/aimem-memory',
  chunk: 'client.document-panel.js',
  factory() {
    const labels = {
      title: 'aimem 本地文档', intro: '在此面板里预览、保存或检索本机原文摘录。不上传文件，不发送给模型，不写入聊天。',
      close: '关闭面板', operation: '操作', file: '单文件', directory: '目录初始化 / 增量', search: '查原文', retract: '撤回摘录',
      path: '本机文件绝对路径', directoryPath: '本机目录绝对路径',
      store: '本机独立存储目录（绝对路径，须已存在）', project: '项目名',
      question: '要查找的内容', candidate: '候选 ID', range: 'Excel 范围（可选：工作表号 起始行 起始列 结束行 结束列）',
      rangeError: '请输入五个正整数，例如 1 1 1 20 12。',
      required: '请填写本操作所需字段。', preview: '预览', pending: '正在处理…',
      fileConfirm: '确认保存所示摘录', directoryConfirm: '确认保存新增和变更的摘录', retractConfirm: '确认撤回所示摘录',
      discard: '取消确认', cancelled: '已取消确认，未提交更改。',
      awaiting: '以下为预览；只有点击确认按钮才会提交。', completed: '已返回结果。',
      failed: '未完成。请检查本机路径、项目和文件格式后重试。',
      uncertain: '提交结果未确认。请先重新预览或检索核对，不要直接重试。',
      empty: '没有匹配的已保存摘录。', clipped: '还有未显示的项目。',
      additions: '新增', changed: '修改', unchanged: '未变化', removed: '已移除（不自动撤回旧摘录）',
    };
    const renderLimit = 500;

    function mountDocumentPanel(doc, request, onClose) {
      const create = (tag, text) => {
        const el = doc.createElement(tag);
        if (typeof text === 'string') el.textContent = text;
        return el;
      };
      const button = text => {
        const el = create('button', text);
        el.type = 'button';
        return el;
      };
      const previousFocus = doc.activeElement;
      const dialog = create('dialog');
      dialog.setAttribute('aria-label', labels.title);
      dialog.setAttribute('translate', 'no');
      dialog.style.cssText = 'box-sizing:border-box;width:min(42rem,calc(100vw - 2rem));max-height:calc(100dvh - 2rem);overflow:auto;padding:1.25rem;border-radius:.65rem;color:CanvasText;background:Canvas;color-scheme:light dark;';
      const closeButton = button(labels.close);
      const form = create('form');
      form.autocomplete = 'off';
      form.noValidate = true;
      const controls = create('fieldset');
      controls.style.cssText = 'display:grid;gap:.75rem;border:0;padding:0;margin:0;min-width:0;';
      const selectMode = create('select');
      for (const mode of ['file', 'directory', 'search', 'retract']) {
        const option = create('option', labels[mode]);
        option.value = mode;
        selectMode.append(option);
      }
      const label = (caption, input) => {
        const wrap = create('label');
        wrap.style.cssText = 'display:grid;gap:.25rem;min-width:0;';
        const text = create('span', caption);
        wrap.append(text, input);
        return {wrap, text, input};
      };
      const field = (caption, size) => {
        const input = create('input');
        input.type = 'text';
        input.maxLength = size;
        input.autocomplete = 'off';
        input.spellcheck = false;
        input.setAttribute('autocapitalize', 'off');
        input.style.setProperty('min-width', '0');
        return label(caption, input);
      };
      const path = field(labels.path, 2048);
      const store = field(labels.store, 2048);
      const project = field(labels.project, 100);
      const question = field(labels.question, 240);
      const candidate = field(labels.candidate, 100);
      const range = field(labels.range, 64);
      range.input.placeholder = '1 1 1 20 12';
      const submit = create('button', labels.preview);
      submit.type = 'submit';
      controls.append(label(labels.operation, selectMode).wrap, path.wrap, store.wrap, project.wrap, question.wrap, candidate.wrap, range.wrap, submit);
      form.append(controls);
      const status = create('p');
      status.setAttribute('role', 'status');
      const output = create('section');
      output.style.cssText = 'overflow-wrap:anywhere;';
      const confirm = button('');
      const discard = button(labels.discard);
      const actions = create('div');
      actions.append(confirm, discard);
      actions.hidden = true;
      dialog.append(closeButton, create('h2', labels.title), create('p', labels.intro), form, status, output, actions);

      const fields = [path, store, project, question, candidate, range];
      let disposed = false;
      let active;
      let token;

      function clearConfirmation() {
        token = undefined;
        actions.hidden = true;
      }
      function close() {
        if (disposed) return;
        disposed = true;
        active?.abort();
        clearConfirmation();
        for (const {input} of fields) input.value = '';
        output.replaceChildren();
        status.textContent = '';
        if (dialog.open) dialog.close();
        dialog.remove();
        if (previousFocus?.isConnected) previousFocus.focus();
        onClose();
      }
      function modeChanged() {
        const action = selectMode.value;
        path.wrap.hidden = action !== 'file' && action !== 'directory';
        path.wrap.style.display = path.wrap.hidden ? 'none' : 'grid';
        path.text.textContent = action === 'directory' ? labels.directoryPath : labels.path;
        for (const [entry, visible] of [[question, action === 'search'], [candidate, action === 'retract'], [range, action === 'file']]) {
          entry.wrap.hidden = !visible;
          entry.wrap.style.display = visible ? 'grid' : 'none';
        }
        submit.textContent = action === 'search' ? labels.search : labels.preview;
      }
      function resetPreview() {
        clearConfirmation();
        output.replaceChildren();
        status.textContent = '';
      }
      function fill(action) {
        const payload = {action};
        for (const [name, entry] of [['path', path], ['store', store], ['project', project], ['question', question], ['candidate_id', candidate]]) {
          if (!entry.wrap.hidden && entry.input.value.trim()) payload[name] = entry.input.value.trim();
        }
        const required = action === 'file' ? ['path'] : ['store', 'project', {directory: 'path', search: 'question', retract: 'candidate_id'}[action]];
        if (required.some(name => !(name in payload)) || ((payload.store === undefined) !== (payload.project === undefined))) {
          status.textContent = labels.required;
          return undefined;
        }
        if (action === 'file' && range.input.value.trim()) {
          const value = range.input.value.trim().split(/[\s,]+/u);
          if (!/\.xlsx$/iu.test(payload.path) || value.length !== 5 || !value.every(part => /^\d+$/u.test(part) && Number.isSafeInteger(Number(part)) && Number(part) > 0)) {
            status.textContent = labels.rangeError;
            return undefined;
          }
          payload.xlsx_window = value.map(Number);
        }
        return payload;
      }
      function render(result, action) {
        if (!result || typeof result !== 'object') return;
        const write = (tag, value) => {
          if (typeof value !== 'string' || !value) return;
          const item = create(tag, value);
          item.dir = 'auto';
          item.style.whiteSpace = 'pre-wrap';
          output.append(item);
        };
        if (action === 'file' && Array.isArray(result.excerpts)) {
          write('p', result.path ?? result.filename);
          for (const item of result.excerpts.slice(0, 8)) {
            if (!item || typeof item !== 'object') continue;
            write('h3', item.locator);
            write('blockquote', item.quote);
          }
        } else if (action === 'directory' && ['additions', 'changed', 'unchanged', 'removed'].every(key => Array.isArray(result[key]))) {
          write('p', result.root);
          for (const key of ['additions', 'changed', 'unchanged', 'removed']) {
            const group = result[key];
            write('h3', labels[key] + '（' + group.length + '）');
            for (const item of group.slice(0, renderLimit)) write('div', typeof item === 'string' ? item : item?.name);
            if (group.length > renderLimit) write('p', labels.clipped);
          }
        } else if (action === 'search' && Array.isArray(result.citations)) {
          if (!result.citations.length) write('p', labels.empty);
          for (const item of result.citations.slice(0, 3)) {
            if (!item || typeof item !== 'object') continue;
            write('h3', item.locator);
            write('blockquote', item.excerpt ?? item.quote);
            if (typeof item.memory_id === 'string') write('p', labels.candidate + '：' + item.memory_id);
          }
        } else if (action === 'retract' && typeof result.excerpt === 'string') {
          if (typeof result.candidate_id === 'string') write('p', labels.candidate + '：' + result.candidate_id);
          write('blockquote', result.excerpt);
        } else {
          write('pre', JSON.stringify(result, null, 2));
        }
      }
      async function run(payload) {
        if (disposed || active) return;
        const controller = new AbortController();
        active = controller;
        resetPreview();
        controls.disabled = true;
        status.textContent = labels.pending;
        try {
          const reply = await request(payload, controller.signal);
          if (disposed || controller.signal.aborted) return;
          if (reply?.ok !== true) {
            status.textContent = payload.action === 'commit' ? labels.uncertain : labels.failed;
            return;
          }
          render(reply.result, payload.action);
          const canConfirm = ['file', 'directory', 'retract'].includes(payload.action) && payload.store !== undefined && payload.project !== undefined;
          if (canConfirm && typeof reply.token === 'string' && reply.token) {
            token = reply.token;
            confirm.textContent = labels[payload.action + 'Confirm'];
            actions.hidden = false;
            status.textContent = labels.awaiting;
          } else {
            status.textContent = labels.completed;
          }
        } catch (_error) {
          if (!disposed && !controller.signal.aborted) status.textContent = payload.action === 'commit' ? labels.uncertain : labels.failed;
        } finally {
          if (!disposed) controls.disabled = false;
          active = undefined;
        }
      }
      form.addEventListener('submit', event => {
        event.preventDefault();
        if (disposed || active) return;
        resetPreview();
        const payload = fill(selectMode.value);
        if (payload) void run(payload);
      });
      form.addEventListener('input', () => { if (!active) resetPreview(); });
      selectMode.addEventListener('change', () => { resetPreview(); modeChanged(); });
      confirm.addEventListener('click', () => {
        if (disposed || active || token === undefined) return;
        const approved = token;
        clearConfirmation();
        void run({action: 'commit', token: approved});
      });
      discard.addEventListener('click', () => { resetPreview(); status.textContent = labels.cancelled; });
      closeButton.addEventListener('click', close);
      dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
      dialog.addEventListener('close', close);
      modeChanged();
      doc.body.append(dialog);
      try {
        dialog.showModal();
        path.input.focus();
      } catch (error) {
        close();
        throw error;
      }
      return {close, focus: () => closeButton.focus()};
    }
    return {mountDocumentPanel};
  },
});
