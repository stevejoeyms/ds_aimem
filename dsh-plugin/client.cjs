'use strict';

// DSH serves this as a classic script. The loader materializes the factory
// before Cordis applies the plugin; registration itself belongs to its effect.
window.__ModuleLoader__.load({
  id: '@local/aimem-memory',
  factory(require) {
    const name = 'aimem';
    const marker = '@' + name;
    const candidate = {
      name,
      label: marker,
      description: 'Search personal memory',
    };

    return {
      inject: ['inputTriggers', 'connection'],
      apply(ctx) {
        const source = {
          trigger: '@',
          name: 'aimem-memory',
          order: 1,
          showGroupTitle: false,
          async candidates(_session, { query, quoted, drilled, signal }) {
            // Leave bare @, quoted paths and directory drill-down to the
            // native picker. A ready row can take the keyboard highlight
            // before slower file/session results, regardless of visual order.
            if (signal.aborted || quoted || drilled || !query) return [];
            return name.startsWith(query.toLowerCase()) ? [candidate] : [];
          },
          onPick({ candidate: picked, action }) {
            if (action !== 'pick' || picked.name !== name) return undefined;
            // The host recognizes leading /name, not inline skill markup.
            // Keep @aimem literal so model-side guidance can interpret it.
            return { text: marker + ' ' };
          },
        };
        ctx.effect(() => ctx.inputTriggers.registerSource(source), 'aimem: @ source');
        ctx.effect(() => {
          const connection = ctx.connection;
          const documentName = 'aimem-documents';
          const documentCandidate = {
            name: documentName,
            label: '/aimem-documents',
            description: '打开本机文档面板（不发送聊天）',
          };
          let disposed = false;
          let opening;
          let panel;
          const request = async (payload, signal) => {
            const reply = await connection.rpc.call('/api', 'aimem/documents', {args: {request: payload}}, signal);
            return reply?.ok === true ? reply.value : undefined;
          };
          const available = async signal => {
            try {
              const reply = await request({action: 'availability'}, signal);
              return !disposed && !signal.aborted && reply?.ok === true && reply.result?.available === true;
            } catch (_error) {
              return false;
            }
          };
          const clearPanel = () => {
            opening?.abort();
            opening = undefined;
            panel?.close();
            panel = undefined;
          };
          async function openPanel() {
            if (panel) return panel.focus();
            if (opening || disposed) return;
            const controller = new AbortController();
            opening = controller;
            try {
              if (!await available(controller.signal)) return;
              const {mountDocumentPanel} = await require.async('./client.document-panel.js');
              if (disposed || controller.signal.aborted) return;
              panel = mountDocumentPanel(document, request, () => { panel = undefined; });
            } catch (_error) {
              if (!disposed && !controller.signal.aborted) {
                window.alert('无法打开 aimem 本地文档面板，请刷新页面后重试。');
              }
            } finally {
              if (opening === controller) opening = undefined;
            }
          }
          const unregister = ctx.inputTriggers.registerSource({
            trigger: '/',
            name: 'aimem-documents-panel',
            order: 50,
            showGroupTitle: false,
            async candidates(_session, {query, quoted, drilled, position, signal}) {
              const term = query.toLowerCase();
              if (disposed || signal.aborted || quoted || drilled || position !== 'leading' || !term || !documentName.startsWith(term)) return [];
              return await available(signal) ? [documentCandidate] : [];
            },
            onPick({candidate: picked, action, via, position}) {
              if (disposed || action !== 'pick' || via !== 'menu' || position !== 'leading' || picked !== documentCandidate) return undefined;
              void openPanel();
              // The rc.5 input controller handles this without a claim or text insertion.
              return 'handled';
            },
          });
          const unsubscribe = connection.generation.subscribe(clearPanel);
          return () => {
            disposed = true;
            unregister();
            unsubscribe();
            clearPanel();
          };
        }, 'aimem: local documents');
      },
    };
  },
});
