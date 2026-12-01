// CodeMirror загружается из локальной сборки. При сбое используется textarea.
const LOAD_TIMEOUT_MS = 10000;

let modulesPromise = null;

function loadCodeMirror() {
    if (!modulesPromise) {
        modulesPromise = import('../vendor/vault-editor.js');
        modulesPromise.catch(() => { modulesPromise = null; });
    }
    return modulesPromise;
}

async function waitForEditor(signal) {
    signal?.throwIfAborted();
    let timer;
    let onAbort;
    const deadline = new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error('timeout')), LOAD_TIMEOUT_MS);
        onAbort = () => reject(signal.reason);
        signal?.addEventListener('abort', onAbort, { once: true });
    });
    try {
        return await Promise.race([loadCodeMirror(), deadline]);
    } finally {
        clearTimeout(timer);
        signal?.removeEventListener('abort', onAbort);
    }
}

function createTextareaEditor(parent, { doc, onChange }) {
    const textarea = document.createElement('textarea');
    textarea.className = 'vault-textarea';
    textarea.spellcheck = false;
    textarea.value = doc;
    textarea.setAttribute('aria-label', 'Исходный текст заметки');
    const input = () => onChange(textarea.value);
    textarea.addEventListener('input', input);
    parent.replaceChildren(textarea);
    return {
        kind: 'textarea',
        getValue: () => textarea.value,
        setValue: (text) => { textarea.value = text; },
        focus: () => textarea.focus(),
        destroy: () => {
            textarea.removeEventListener('input', input);
            textarea.remove();
        },
    };
}

function createCodeMirrorEditor(parent, { doc, onChange }, cm) {
    const { basicSetup, EditorState, EditorView, markdown, oneDark } = cm;
    let silent = false;
    const view = new EditorView({
        parent,
        state: EditorState.create({
            doc,
            extensions: [
                basicSetup,
                markdown(),
                oneDark,
                EditorView.lineWrapping,
                EditorView.theme({
                    '&': { height: '100%', fontSize: '14px', backgroundColor: 'transparent' },
                    '.cm-scroller': {
                        fontFamily: '"JetBrains Mono", ui-monospace, monospace',
                        lineHeight: '1.6',
                    },
                    '.cm-gutters': { backgroundColor: 'transparent', border: 'none' },
                    '.cm-content': { padding: '12px 0 40vh' },
                }, { dark: true }),
                EditorView.updateListener.of((update) => {
                    if (update.docChanged && !silent) onChange(update.state.doc.toString());
                }),
            ],
        }),
    });
    return {
        kind: 'codemirror',
        getValue: () => view.state.doc.toString(),
        setValue: (text) => {
            // Замена текста извне (загрузка новой версии) — не правка пользователя.
            silent = true;
            view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: text } });
            silent = false;
        },
        focus: () => view.focus(),
        destroy: () => view.destroy(),
    };
}

/**
 * Создаёт редактор в `parent`. `onChange(text)` вызывается на каждую правку
 * пользователя. Возвращает { kind, getValue, setValue, focus, destroy }.
 */
export async function createEditor(parent, options) {
    parent.replaceChildren();
    try {
        const cm = await waitForEditor(options.signal);
        if (options.signal?.aborted) return null;
        return createCodeMirrorEditor(parent, options, cm);
    } catch (error) {
        if (options.signal?.aborted) return null;
        console.warn('CodeMirror недоступен, используется textarea:', error);
        return createTextareaEditor(parent, options);
    }
}
