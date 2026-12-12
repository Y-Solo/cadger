// The cadger pane: the box's state, its engines, and the actions that make a bare
// machine serve (Install, Update images) plus Wake for one that sleeps.
//
// Every call goes to this plugin's own backend (/api/plugins/cadger/...), which holds
// the token - the renderer never sees it. Written the way a DISK plugin has to be:
// plain ESM loaded uncompiled, so the UI is built with jsx() calls rather than JSX
// syntax, its CSS is injected once (Tailwind never scans a plugin's source), and every
// colour comes from a theme variable.
import { jsx } from 'react/jsx-runtime'
import { useCallback, useEffect, useState } from 'react'
import { Button, StatusDot, ROUTES_AREA, SIDEBAR_NAV_AREA } from '@hermes/plugin-sdk'

// register() hands us the ctx.rest bridge: (path, options) -> parsed JSON.
let rest = async () => ({ error: 'cadger plugin is not registered' })

const CSS = `
.cadger-pane{display:flex;flex-direction:column;padding:12px 12px 12px;height:100%;overflow-y:auto;scrollbar-gutter:stable}
.cadger-head{display:flex;align-items:center;gap:8px;padding:0 0 10px}
.cadger-title{font-size:13px;font-weight:600;color:var(--ui-text-primary);letter-spacing:-.01em}
.cadger-state{font-size:11px;color:var(--ui-text-tertiary);margin-left:auto;text-align:right}
.cadger-sect{display:flex;flex-direction:column;gap:1px}
.cadger-label{font-size:10px;letter-spacing:.08em;text-transform:uppercase;color:var(--ui-text-quaternary);padding:14px 2px 5px}
.cadger-sect:first-of-type .cadger-label{padding-top:2px}
.cadger-kv{display:flex;gap:8px;font-size:11px;line-height:18px;padding:0 2px;min-width:0}
.cadger-kv dt{color:var(--ui-text-quaternary);min-width:64px;flex-shrink:0}
.cadger-kv dd{color:var(--ui-text-secondary);margin:0;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cadger-row{display:flex;align-items:center;gap:8px;min-height:26px;padding:0 4px;border-radius:5px;min-width:0}
.cadger-row:hover{background:var(--chrome-action-hover)}
.cadger-row-name{font-size:12px;color:var(--ui-text-primary);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cadger-row[data-current=true] .cadger-row-name{color:var(--ui-accent)}
.cadger-row-sub{font-size:10.5px;color:var(--ui-text-quaternary);margin-left:auto;flex-shrink:0}
.cadger-row-act{display:flex;flex-shrink:0;opacity:0}
.cadger-row:hover .cadger-row-act,.cadger-row:focus-within .cadger-row-act{opacity:1}
.cadger-row[data-busy=true] .cadger-row-act{opacity:1}
@media(hover:none){.cadger-row-act{opacity:1}}
.cadger-note{font-size:11px;line-height:1.6;color:var(--ui-text-tertiary);padding:4px 2px;margin:0}
.cadger-hint{font-size:11px;line-height:1.6;color:var(--ui-text-tertiary);padding:6px 2px 0}
.cadger-code{font-family:var(--font-mono,monospace);font-size:10.5px;color:var(--ui-text-secondary);display:block;padding:1px 0}
.cadger-warn{font-size:11px;line-height:1.55;color:var(--ui-text-secondary);border-left:2px solid var(--ui-text-quaternary);padding:3px 0 3px 8px;margin:8px 0 0;word-break:break-word}
.cadger-foot{display:flex;align-items:center;gap:6px;margin-top:auto;padding-top:14px}
.cadger-foot .cadger-spacer{flex:1}
/* The PAGE reuses the same panel: the pane is a narrow dock, this is a readable width. */
.cadger-page{height:100%;overflow-y:auto}
.cadger-page .cadger-pane{max-width:640px;margin:0 auto;padding:22px 24px 28px}
.cadger-page .cadger-title{font-size:15px}
.cadger-page .cadger-label{padding-top:20px}
.cadger-page .cadger-kv,.cadger-page .cadger-row{font-size:12.5px;min-height:30px}
`

function Section(props) {
  return jsx('div', {
    className: 'cadger-sect',
    children: [
      jsx('div', { className: 'cadger-label', children: props.label }),
      ...props.children,
    ],
  })
}

function KeyValue(props) {
  return jsx('dl', {
    className: 'cadger-kv',
    children: [
      jsx('dt', { children: props.k }),
      jsx('dd', { title: String(props.v), children: props.v }),
    ],
  })
}

function EngineRow(props) {
  const e = props.engine
  const installing = props.busy === 'install-' + e.name
  return jsx('div', {
    className: 'cadger-row',
    'data-current': Boolean(e.current),
    'data-busy': installing,
    children: [
      jsx(StatusDot, { status: e.current ? 'success' : 'idle' }),
      jsx('span', { className: 'cadger-row-name', children: e.title || e.name }),
      jsx('span', { className: 'cadger-row-sub', children: e.image ? 'registry' : 'source build' }),
      jsx('span', {
        className: 'cadger-row-act',
        children: jsx(Button, {
          size: 'micro',
          variant: 'secondary',
          disabled: Boolean(props.busy),
          onClick: () => props.onInstall(e.name),
          children: installing ? 'installing…' : 'Install',
        }),
      }),
    ],
  })
}

export function CadgerPane() {
  const [snap, setSnap] = useState({ status: null, engines: null, provision: null })
  const [busy, setBusy] = useState('')
  const [error, setError] = useState(null)

  const refresh = useCallback(async () => {
    try {
      const [status, engines, provision] = await Promise.all([
        rest('/status', { timeoutMs: 8000 }),
        rest('/engines', { timeoutMs: 8000 }),
        rest('/provision', { timeoutMs: 8000 }),
      ])
      setSnap({ status, engines, provision })
      setError(null)
    } catch (err) {
      setError(String((err && err.message) || err))
    }
  }, [])

  useEffect(() => {
    refresh()
    // A cadger box sleeps most of the time: a slow liveness check, not a gauge. The
    // API's /health deliberately does not rearm the machine's idle timer.
    const timer = setInterval(refresh, 15000)
    return () => clearInterval(timer)
  }, [refresh])

  const act = useCallback(async (name, path, body) => {
    setBusy(name)
    try {
      await rest(path, { method: 'POST', body, timeoutMs: 60000 })
      setError(null)
    } catch (err) {
      setError(String((err && err.message) || err))
    } finally {
      setBusy('')
      refresh()
    }
  }, [refresh])

  const { status, engines, provision } = snap
  const configured = Boolean(status && status.configured)
  const reachable = Boolean(status && (status.health_status === 200 || status.health_status === 503))
  const state = status && status.health ? status.health.state : null

  const label = !status ? 'checking…'
    : !configured ? 'not configured'
    : !reachable ? 'asleep or unreachable'
    : state === 'busy' ? 'busy · a human holds the GPU' : 'free'
  const dot = !status || !configured || error ? 'error'
    : !reachable ? 'idle'
    : state === 'busy' ? 'warning' : 'success'

  const engineList = (engines && engines.engines) || []
  const children = [
    jsx('div', { key: 'head', className: 'cadger-head', children: [
      jsx(StatusDot, { status: dot }),
      jsx('span', { className: 'cadger-title', children: 'cadger' }),
      jsx('span', { className: 'cadger-state', children: label }),
    ] }),
  ]

  if (error) {
    children.push(jsx('p', { key: 'err', className: 'cadger-warn', children: error }))
  }

  if (!configured) {
    children.push(jsx('div', { key: 'cfg-missing', children: [
      jsx('p', { className: 'cadger-note', children:
        'This pane needs what the machine printed at the end of its install. Put these in this profile\u2019s .env, then reopen the pane:' }),
      jsx('div', { style: { padding: '6px 2px 0' }, children:
        ['CADGER_URL', 'CADGER_TOKEN', 'CADGER_MAC'].map((k) =>
          jsx('code', { key: k, className: 'cadger-code', children: k + '=' })) }),
    ] }))
  } else {
    children.push(jsx(Section, { key: 'cfg', label: 'machine', children: [
      jsx(KeyValue, { key: 'e', k: 'engine', v: (status.config && status.config.engine) || 'none deployed' }),
      jsx(KeyValue, { key: 'i', k: 'idle off', v: (status.config && status.config.idle_timeout) > 0
        ? status.config.idle_timeout + ' s' : 'never' }),
      jsx(KeyValue, { key: 's', k: 'state', v: state || '—' }),
    ] }))
  }

  if (configured && engineList.length) {
    children.push(jsx(Section, { key: 'eng', label: 'engines', children: [
      ...engineList.map((e) => jsx(EngineRow, {
        key: e.name,
        engine: e,
        busy,
        onInstall: (n) => act('install-' + n, '/engines/install', { name: n }),
      })),
      jsx('p', { key: 'eng-hint', className: 'cadger-hint', children:
        'Install pulls that engine\u2019s pinned image and starts it. A machine installed bare has no engine until you do.' }),
    ] }))
  }

  if (provision && (provision.pending || provision.last)) {
    children.push(jsx(Section, { key: 'prov', label: 'provisioning', children: [
      provision.pending
        ? jsx(KeyValue, { key: 'p', k: 'in flight', v: provision.pending })
        : null,
      provision.last
        ? jsx(KeyValue, { key: 'l', k: 'last', v:
            `${provision.last.action} · ${provision.last.ok ? 'ok' : 'failed'}` })
        : null,
      provision.last && provision.last.note
        ? jsx('p', { key: 'n', className: 'cadger-note', children: provision.last.note })
        : null,
    ] }))
  }

  children.push(jsx('div', { key: 'foot', className: 'cadger-foot', children: [
    jsx(Button, { key: 'w', size: 'micro', variant: 'secondary',
      disabled: Boolean(busy) || !configured,
      onClick: () => act('wake', '/wake'),
      children: busy === 'wake' ? 'waking…' : 'Wake' }),
    jsx(Button, { key: 'u', size: 'micro', variant: 'ghost',
      disabled: Boolean(busy) || !configured,
      onClick: () => act('update', '/engines/update'),
      children: busy === 'update' ? 'updating…' : 'Update images' }),
    jsx('span', { key: 'sp', className: 'cadger-spacer' }),
    jsx(Button, { key: 'r', size: 'micro', variant: 'ghost', onClick: refresh, children: 'Refresh' }),
  ] }))

  return jsx('div', { className: 'cadger-pane', children })
}

export function CadgerPage() {
  return jsx('div', { className: 'cadger-page', children: jsx(CadgerPane, {}) })
}

export default {
  id: 'cadger',
  name: 'cadger',
  description: 'Status, engines and engine installs for a cadger box.',
  register(ctx) {
    rest = (path, options) => ctx.rest(path, options)
    // A disk plugin's CSS is never scanned by Tailwind: inject it once, remove it on
    // unload, and keep every colour on a theme variable.
    const style = document.createElement('style')
    style.textContent = CSS
    document.head.append(style)
    if (ctx.onDispose) ctx.onDispose(() => style.remove())

    // A PAGE is where a control panel belongs - it gets the width to breathe, and a
    // nav row so it is reachable like any built-in view. The PANE is the same panel
    // docked beside the chat, for a glance at the state while working.
    ctx.register({
      id: 'cadger.page',
      area: ROUTES_AREA,
      data: { path: '/cadger' },
      render: () => jsx(CadgerPage, {}),
    })
    ctx.register({
      id: 'cadger.nav',
      area: SIDEBAR_NAV_AREA,
      data: { path: '/cadger', label: 'cadger', codicon: 'server' },
    })
    ctx.register({
      id: 'cadger.pane',
      area: 'panes',
      order: 60,
      render: () => jsx(CadgerPane, {}),
      data: { placement: 'right', width: '300px' },
    })
  },
}
