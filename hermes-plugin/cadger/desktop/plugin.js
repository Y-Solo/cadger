// The cadger pane. A docked pane beside the chat: the box's state, its engines (with
// the Update button this feature exists for), and a Wake button for a machine that
// sleeps. Every call goes to this plugin's own backend (/api/plugins/cadger/...), which
// holds the token - the renderer never sees it.
//
// Written against the desktop plugin SDK: plain ESM loaded uncompiled, so UI is built
// with jsx() calls rather than JSX syntax, colours come from the theme variables, and
// nothing but the SDK and react is imported.
import { jsx } from 'react/jsx-runtime'
import { useCallback, useEffect, useState } from 'react'
import { Button, StatusDot, Skeleton, EmptyState, cn } from '@hermes/plugin-sdk'

// register() hands us the ctx.rest bridge: (path, options) -> parsed JSON.
let rest = async () => ({ error: 'cadger plugin is not registered' })

const small = { fontSize: '12px' }
const dim = { color: 'var(--ui-text-quaternary)' }
const mid = { color: 'var(--ui-text-secondary)' }

function Row(props) {
  return jsx('div', {
    style: { display: 'flex', gap: '8px', alignItems: 'baseline', ...small },
    children: [
      jsx('span', { style: { ...dim, minWidth: '72px' }, children: props.label }),
      jsx('span', { style: mid, children: props.value }),
    ],
  })
}

function EngineRow(props) {
  const e = props.engine
  const busy = props.busy === 'install-' + e.name
  return jsx('div', {
    style: { display: 'flex', gap: '8px', alignItems: 'baseline', ...small },
    children: [
      jsx(StatusDot, { status: e.current ? 'success' : 'idle' }),
      jsx('span', { style: { ...mid, minWidth: '72px' }, children: e.title || e.name }),
      jsx('span', {
        style: { ...dim, flex: 1 },
        children: e.image ? 'registry' : (e.installed_ref || 'source build'),
      }),
      // Installing an engine is the API pulling its pinned image and wrapping it with
      // cadger's supervisor, then starting it. A bare install deploys none, so this is
      // the button that makes a machine serve.
      jsx(Button, {
        size: 'sm',
        variant: 'ghost',
        disabled: busy,
        onClick: () => props.onInstall(e.name),
        children: busy ? '…' : 'Install',
      }),
    ],
  })
}

function CadgerPane() {
  const [status, setStatus] = useState(null)
  const [engines, setEngines] = useState(null)
  const [provision, setProvision] = useState(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState(null)

  const refresh = useCallback(async () => {
    try {
      const answers = await Promise.all([
        rest('/status', { timeoutMs: 8000 }),
        rest('/engines', { timeoutMs: 8000 }),
        rest('/provision', { timeoutMs: 8000 }),
      ])
      setStatus(answers[0])
      setEngines(answers[1])
      setProvision(answers[2])
      setError(null)
    } catch (err) {
      setError(String((err && err.message) || err))
    }
  }, [])

  useEffect(() => {
    refresh()
    // A cadger box sleeps most of the time: this is a slow liveness check, not a gauge.
    // /health deliberately does not rearm the machine's idle timer, so polling is safe.
    const timer = setInterval(refresh, 15000)
    return () => clearInterval(timer)
  }, [refresh])

  const act = useCallback(async (name, path, body) => {
    setBusy(name)
    try {
      const out = await rest(path, { method: 'POST', body, timeoutMs: 60000 })
      setError(null)
      return out
    } catch (err) {
      setError(String((err && err.message) || err))
    } finally {
      setBusy('')
      refresh()
    }
  }, [refresh])

  const reachable = status && (status.health_status === 200 || status.health_status === 503)
  const state = status && status.health ? status.health.state : null
  const dot = !status || !status.configured || error ? 'error'
    : !reachable ? 'idle'
    : state === 'busy' ? 'warning' : 'success'
  const label = !status ? '…'
    : !status.configured ? 'not configured'
    : !reachable ? 'asleep or unreachable'
    : state === 'busy' ? 'busy — a human holds the GPU' : 'free'

  const head = jsx('div', {
    style: { display: 'flex', alignItems: 'center', gap: '8px' },
    children: [
      jsx(StatusDot, { status: dot }),
      jsx('span', { style: { fontWeight: 600 }, children: 'cadger' }),
      jsx('span', { style: { ...dim, ...small }, children: label }),
    ],
  })

  const notice = !status && !error
    ? jsx(Skeleton, { style: { height: '32px' } })
    : !status || !status.configured
      ? jsx(EmptyState, {
          title: 'Not configured',
          description: 'Set CADGER_URL and CADGER_TOKEN (the token cadger printed at install) for this plugin.',
        })
      : null

  const config = status && status.config
    ? jsx('div', {
        style: { display: 'flex', flexDirection: 'column', gap: '4px' },
        children: [
          jsx(Row, { label: 'engine', value: status.config.engine || '—' }),
          jsx(Row, {
            label: 'idle off',
            value: (status.config.idle_timeout || 0) > 0 ? (status.config.idle_timeout + ' s') : 'never',
          }),
        ],
      })
    : null

  const engineList = engines && engines.engines ? engines.engines : []
  const enginesBlock = jsx('div', {
    style: { display: 'flex', flexDirection: 'column', gap: '6px' },
    children: [
      jsx('div', {
        style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between' },
        children: [
          jsx('span', { style: { ...dim, ...small }, children: 'engines' }),
          jsx(Button, {
            size: 'sm',
            variant: 'secondary',
            disabled: busy === 'update',
            onClick: () => act('update', '/engines/update'),
            children: busy === 'update' ? 'updating…' : 'Update engines',
          }),
        ],
      }),
      ...engineList.map((e) => jsx(EngineRow, {
        key: e.name,
        engine: e,
        busy,
        onInstall: (n) => act('install-' + n, '/engines/install', { name: n }),
      })),
    ],
  })

  const lastUpdate = provision && provision.last
    ? jsx('div', {
        style: { ...dim, ...small },
        children: 'last update: ' + (provision.last.ok ? 'ok' : 'failed') + ' — ' + (provision.last.note || ''),
      })
    : null

  const actions = jsx('div', {
    style: { display: 'flex', gap: '8px' },
    children: [
      jsx(Button, {
        size: 'sm',
        variant: 'secondary',
        disabled: busy === 'wake',
        onClick: () => act('wake', '/wake'),
        children: busy === 'wake' ? 'waking…' : 'Wake',
      }),
      jsx(Button, { size: 'sm', variant: 'ghost', onClick: refresh, children: 'Refresh' }),
    ],
  })

  return jsx('div', {
    style: { display: 'flex', flexDirection: 'column', gap: '10px', padding: '10px', height: '100%', overflowY: 'auto' },
    children: [
      head,
      error ? jsx('div', { style: { ...mid, ...small }, children: error }) : null,
      notice,
      config,
      enginesBlock,
      lastUpdate,
      actions,
    ],
  })
}

export default {
  id: 'cadger',
  name: 'cadger',
  register(ctx) {
    rest = (path, options) => ctx.rest(path, options)
    ctx.register({
      id: 'cadger.pane',
      area: 'panes',
      order: 60,
      render: () => jsx(CadgerPane, {}),
      data: { placement: 'right', width: '320px' },
    })
  },
}
