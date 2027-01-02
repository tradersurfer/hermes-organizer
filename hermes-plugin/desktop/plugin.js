// Hermes Organizer — live page (v0.5.0).
//
// A single ESM file, loaded uncompiled. It imports only the three
// specifiers the loader resolves and builds UI with jsx()/jsxs() calls
// (JSX syntax would not parse).
//
// The page is a VIEW over the files the agent tools write. It never
// touches a file itself: approve, rename and undo all go through the backend
// (dashboard/plugin_api.py) and the same gates the command line uses.
// Nothing is renamed until the user has approved exact files, seen the
// exact plan, and confirmed it.
//
// Layout uses inline styles with theme variables: Desktop ships only the
// utility classes its own code uses, so a class the app never needed
// would silently do nothing here. State is always written in words, never
// shown by color alone.
//
// Live updates: a socket that reports every file change, with a poll as
// the fallback (the socket is a no-op on OAuth remotes).
import { Badge, Button, Checkbox, EmptyState, PALETTE_AREA, ROUTES_AREA, SIDEBAR_NAV_AREA, Select, SelectContent, SelectItem, SelectTrigger, SelectValue, host } from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

const PLUGIN_ID = 'hermes-organizer'
const ROUTE = '/organizer'
const POLL_MS = 5000
const NEWEST = 'newest'

const DIM = 'var(--ui-text-tertiary)'
const LINE = '1px solid var(--ui-stroke-tertiary)'
const CARD = 'var(--ui-bg-quaternary)'

// The five things a person needs to tell apart, in reading order.
const GROUPS = [
  { key: 'waiting', title: 'Waiting for your OK', statuses: ['proposed', 'restored'] },
  { key: 'approved', title: 'Approved, not moved yet', statuses: ['approved'] },
  { key: 'attention', title: 'Not where it should be', statuses: ['mismatch'] },
  { key: 'review', title: 'Could not name these', statuses: ['review'] },
  { key: 'done', title: 'Done', statuses: ['verified', 'moved'] },
]

const STATUS_BADGE = {
  proposed: null,
  approved: { variant: 'default', text: 'Approved' },
  moved: { variant: 'muted', text: 'Moved, not checked' },
  verified: { variant: 'success', text: 'Checked' },
  mismatch: { variant: 'destructive', text: 'Moved or renamed since' },
  restored: { variant: 'warn', text: 'Undone' },
  review: null,
}

// ---------------------------------------------------------------- helpers

// Files are on Google Drive or on the computer Hermes runs on.
function placeName(place) {
  return place === 'computer' ? 'your folder' : 'Drive'
}

function wrongLine(v) {
  return v.expected_name + ': ' + (v.actual_name ? 'now called ' + v.actual_name : v.error || 'no such file')
}


function plural(n, word) {
  return n + ' ' + word + (n === 1 ? '' : 's')
}

function errorText(err) {
  return String((err && err.message) || err || 'unknown error')
}

function confidencePct(value) {
  return typeof value === 'number' ? Math.round(value * 100) + '% sure' : ''
}

function folderLabel(path) {
  return String(path || '').split('/').filter(Boolean).join(' / ')
}

// Folders that no other folder in the list sits inside: naming
// "Finance / Receipts / 2026" already says its parents are made too.
function deepest(paths) {
  return paths.filter((p) => !paths.some((q) => q !== p && q.startsWith(p)))
}

// A file name that may wrap after an underscore, never mid-extension.
function wrappable(name) {
  return String(name || '').split('_').flatMap((part, i) => (i ? ['_', jsx('wbr', {}, i), part] : [part]))
}

function when(iso) {
  const time = Date.parse(iso || '')
  return Number.isNaN(time) ? '' : new Date(time).toLocaleString([], {
    month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
  })
}

// proposals-20261222-031944-157.json -> "Dec 21, 10:19 PM". A file the
// user named keeps its name.
function scanLabel(name) {
  const m = /^proposals-(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)-\d+\.json$/.exec(name)
  return m ? when(m[1] + '-' + m[2] + '-' + m[3] + 'T' + m[4] + ':' + m[5] + ':' + m[6] + 'Z') : name
}

// ---------------------------------------------------------------- pieces

function Text(props) {
  return jsx('div', {
    title: props.title,
    style: {
      fontSize: props.size || 12,
      lineHeight: 1.45,
      color: props.dim ? DIM : undefined,
      fontWeight: props.strong ? 600 : undefined,
      overflowWrap: 'anywhere',
      ...props.style,
    },
    children: props.children,
  })
}

function Box(props) {
  return jsx('div', {
    role: props.role,
    'aria-live': props.live ? 'polite' : undefined,
    style: {
      display: 'flex', flexDirection: 'column', gap: 6, padding: 10,
      borderRadius: 6, background: CARD, ...props.style,
    },
    children: props.children,
  })
}

function Buttons(props) {
  return jsx('div', {
    style: { display: 'flex', flexWrap: 'wrap', gap: 6 },
    children: props.children,
  })
}

function Tile(props) {
  return jsxs('div', {
    style: {
      flex: '1 1 0', minWidth: 0, padding: '7px 8px', borderRadius: 6,
      background: CARD, opacity: props.value ? 1 : 0.6,
    },
    children: [
      jsx('div', {
        style: { fontSize: 18, fontWeight: 600, lineHeight: 1.2, fontVariantNumeric: 'tabular-nums' },
        children: props.value,
      }),
      jsx('div', { style: { fontSize: 11, color: DIM, lineHeight: 1.3 }, children: props.label }),
    ],
  })
}

function ActivityBar(props) {
  const a = props.activity
  if (!a) return null
  if (a.phase === 'running') {
    const verb = a.kind === 'execute' ? 'Renaming and moving' : 'Scanning'
    const known = typeof a.total === 'number' && a.total > 0
    const share = known ? Math.min(100, Math.round((a.done / a.total) * 100)) : 0
    return jsxs(Box, {
      live: true,
      children: [
        jsx(Text, { strong: true, children: known ? verb + ' ' + a.done + ' of ' + a.total : verb + '…' }),
        jsx('div', {
          role: 'progressbar',
          'aria-valuenow': share, 'aria-valuemin': 0, 'aria-valuemax': 100,
          'aria-label': verb,
          style: { height: 5, borderRadius: 3, background: 'var(--ui-stroke-tertiary)', overflow: 'hidden' },
          children: jsx('div', {
            style: { height: '100%', width: share + '%', background: 'var(--ui-accent)', transition: 'width 300ms' },
          }),
        }),
        a.current ? jsx(Text, { dim: true, size: 11, children: a.current }) : null,
      ],
    })
  }
  if (a.phase === 'failed' || a.phase === 'stalled') {
    return jsx(Box, {
      role: 'alert',
      children: jsx(Text, {
        children: a.phase === 'failed'
          ? a.note || 'The last run stopped.'
          : 'The last ' + (a.kind === 'execute' ? 'run' : 'scan') + ' stopped reporting at ' + a.done + ' of ' + (a.total || '?') + '. Check the agent chat.',
      }),
    })
  }
  return a.note ? jsx(Box, { children: jsx(Text, { children: a.note }) }) : null
}

function FileRow(props) {
  const f = props.file
  const badge = STATUS_BADGE[f.status]
  const kept = f.proposed_filename === f.original_name
  const details = [
    f.subcategory, confidencePct(f.confidence),
    f.date_from === 'file' ? (kept ? 'year' : 'date') + ' is when the file was saved' : '',
  ].filter(Boolean).join(' · ')
  const same = f.duplicate_of ? jsx(Text, { key: 'same', dim: true, size: 11, children: 'Same contents as ' + f.duplicate_of }) : null
  const body = f.proposed_filename
    ? [
        jsx(Text, { key: 'from', dim: true, size: 11, children: kept ? 'Keeps its name' : f.original_name }),
        jsx(Text, { key: 'to', strong: true, title: f.proposed_filename, children: wrappable(f.proposed_filename) }),
        jsx(Text, { key: 'where', dim: true, size: 11, children: folderLabel(f.target_folder_path) }),
        jsxs('div', {
          key: 'meta',
          style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
          children: [
            badge ? jsx(Badge, { variant: badge.variant, children: badge.text }) : null,
            jsx(Text, { dim: true, size: 11, children: details }),
          ],
        }),
        same,
      ]
    : [
        jsx(Text, { key: 'name', children: f.original_name }),
        jsx(Text, { key: 'why', dim: true, size: 11, children: f.held_back || confidencePct(f.confidence) + ', below the 60% needed to suggest a folder' }),
        same,
      ]
  return jsxs(props.onToggle ? 'label' : 'div', {
    style: {
      display: 'flex', gap: 8, padding: '8px 0', borderTop: LINE,
      cursor: props.onToggle ? 'pointer' : undefined,
    },
    children: [
      props.onToggle ? jsx(Checkbox, {
        checked: props.checked,
        disabled: props.disabled,
        onCheckedChange: () => props.onToggle(f.file_id),
        'aria-label': 'Approve ' + f.original_name,
        style: { marginTop: 2 },
      }) : null,
      jsx('div', { style: { minWidth: 0, flex: 1, display: 'flex', flexDirection: 'column', gap: 1 }, children: body }),
    ],
  })
}

// "moved" when every file keeps its name.
function changeWords(steps) {
  return steps.every((s) => s.proposed_filename === s.original_name)
    ? { done: 'moved', act: 'Move ' } : { done: 'renamed and moved', act: 'Rename and move ' }
}

// The approved files a plan or run left alone because another program has
// them open, in words, or null.
function inUseLine(skipped) {
  const names = (skipped || []).filter((s) => s.reason === 'file is in use').map((s) => s.original_name)
  return names.length ? 'Open in another program, so not moved: ' + names.join(', ') + '. Close ' + (names.length === 1 ? 'it' : 'them') + ', then scan again.' : null
}

// What a confirmed click will do, spelled out, then the click itself.
function PlanCard(props) {
  const { plan, busy } = props
  const steps = plan.steps || []
  const refused = plan.refused || []
  const folders = plan.new_folders || []
  const inUse = inUseLine(plan.skipped)
  if (refused.length) {
    return jsxs(Box, {
      role: 'alert',
      children: [
        jsx(Text, { strong: true, children: 'This batch can’t run yet. Nothing was changed.' }),
        ...refused.map((r, i) => jsx(Text, { size: 11, children: r }, 'r' + i)),
        jsx(Buttons, { children: jsx(Button, { size: 'sm', variant: 'outline', onClick: props.onCancel, children: 'Close' }) }),
      ],
    })
  }
  if (!steps.length) {
    return jsxs(Box, {
      children: [
        jsx(Text, { children: inUse || 'Nothing left to do: these files are already in place.' }),
        jsx(Buttons, { children: jsx(Button, { size: 'sm', variant: 'outline', onClick: props.onCancel, children: 'Close' }) }),
      ],
    })
  }
  return jsxs(Box, {
    children: [
      jsx(Text, { strong: true, children: 'Preview: ' + plural(steps.length, 'file') + ' will be ' + changeWords(steps).done }),
      plan.place === 'computer' ? jsx(Text, { size: 11, style: { overflowWrap: 'anywhere' }, children: 'Real files, inside ' + plan.folder }) : null,
      plan.inside ? jsx(Text, { size: 11, children: 'In Google Drive, ' + (plan.inside === 'scanned folder' ? 'inside the folder you scanned' : 'inside ' + plan.inside) }) : null,
      ...steps.map((s) => jsxs('div', {
        children: [
          jsx(Text, { dim: true, size: 11, children: s.original_name }),
          jsx(Text, { size: 11, children: ['→ ' + folderLabel(s.target_folder_path) + ' / ', ...wrappable(s.proposed_filename)] }),
        ],
      }, s.file_id)),
      inUse ? jsx(Text, { size: 11, children: inUse }) : null,
      folders.length ? jsx(Text, { dim: true, size: 11, children: 'New folders: ' + deepest(folders).map(folderLabel).join(', ') }) : null,
      jsx(Text, { dim: true, size: 11, children: 'Nothing is deleted, and you can undo this.' }),
      jsxs(Buttons, {
        children: [
          props.confirming
            ? jsx(Button, { size: 'sm', loading: busy, onClick: props.onConfirm, children: 'Yes, change ' + plural(steps.length, 'file') + ' in ' + placeName(plan.place) })
            : jsx(Button, { size: 'sm', disabled: busy, onClick: props.onAsk, children: changeWords(steps).act + plural(steps.length, 'file') }),
          jsx(Button, { size: 'sm', variant: 'outline', disabled: busy, onClick: props.onCancel, children: 'Not now' }),
        ],
      }),
    ],
  })
}

function UndoCard(props) {
  const items = props.items
  return jsxs(Box, {
    children: [
      jsx(Text, { strong: true, children: 'Undo ' + plural(items.length, 'change') + '?' }),
      jsx(Text, { size: 11, dim: true, children: 'Every change still in this log goes back to its original name and folder:' }),
      ...items.map((r) => jsx(Text, { size: 11, children: r.restore_name }, r.file_id)),
      jsxs(Buttons, {
        children: [
          props.confirming
            ? jsx(Button, { size: 'sm', loading: props.busy, onClick: props.onConfirm, children: 'Yes, put ' + plural(items.length, 'file') + ' back' })
            : jsx(Button, { size: 'sm', disabled: props.busy, onClick: props.onAsk, children: 'Undo ' + plural(items.length, 'change') }),
          jsx(Button, { size: 'sm', variant: 'outline', disabled: props.busy, onClick: props.onCancel, children: 'Keep them' }),
        ],
      }),
    ],
  })
}

// ---------------------------------------------------------------- page

function OrganizerPage(props) {
  const ctx = props.ctx
  const [backend, setBackend] = useState('loading') // loading | ok | error
  const [backendError, setBackendError] = useState('')
  const [board, setBoard] = useState(null)
  // null follows the newest scan; a name pins that scan.
  const [pinned, setPinned] = useState(null)
  const [checked, setChecked] = useState({})
  // The batch being previewed, with the plan the user is looking at.
  const [run, setRun] = useState(null)
  const [undo, setUndo] = useState(null)
  const [confirming, setConfirming] = useState(null) // null | 'run' | 'undo'
  const [busy, setBusy] = useState(null)
  const [notice, setNotice] = useState(null) // { text, bad, lines }
  const mounted = useRef(true)
  const latestLoad = useRef(0)

  const load = useCallback(async () => {
    const ticket = ++latestLoad.current
    try {
      const data = await ctx.rest('/board' + (pinned ? '?file=' + encodeURIComponent(pinned) : ''))
      if (!mounted.current || ticket !== latestLoad.current) return
      if (data && data.status === 'success') {
        setBackend('ok')
        setBoard(data)
      } else {
        setBackend('error')
        setBackendError((data && data.error) || 'The backend returned an error.')
      }
    } catch (err) {
      if (!mounted.current || ticket !== latestLoad.current) return
      setBackend('error')
      setBackendError(errorText(err))
    }
  }, [ctx, pinned])

  useEffect(() => {
    mounted.current = true
    pagesOpen += 1
    load()
    const stopSocket = ctx.socket('/events', () => { load() })
    const stopPoll = ctx.setInterval(() => { load() }, POLL_MS)
    return () => {
      mounted.current = false
      pagesOpen -= 1
      if (typeof stopSocket === 'function') stopSocket()
      if (typeof stopPoll === 'function') stopPoll()
    }
  }, [ctx, load])

  const file = board && board.file
  // Ticks belong to one scan. A new scan starts with none.
  useEffect(() => { setChecked({}) }, [file])

  const rows = useMemo(() => (board && board.rows) || [], [board])
  const selectable = useMemo(
    () => (board && board.look_only ? [] : rows.filter((r) => r.status === 'proposed' || r.status === 'restored')), [board, rows])
  const picked = selectable.filter((r) => checked[r.file_id]).map((r) => r.file_id)

  // One place for every backend call: busy state, errors, refresh.
  const act = useCallback(async (name, fn) => {
    setBusy(name)
    setNotice(null)
    try {
      await fn()
    } catch (err) {
      setNotice({ bad: true, text: errorText(err) })
    } finally {
      if (mounted.current) {
        setBusy(null)
        load()
      }
    }
  }, [load])

  const post = useCallback((path, body, timeoutMs) => ctx.rest(path, { method: 'POST', body, timeoutMs }), [ctx])

  const preview = useCallback(async (batch) => {
    const plan = await post('/plan', { proposals_file: batch.proposals_file, approvals_file: batch.approvals_file }, 300000)
    if (plan.status !== 'success') throw new Error(plan.error || 'The preview failed.')
    setConfirming(null)
    setRun({ batch, plan })
  }, [post])

  const approve = () => act('approve', async () => {
    const out = await post('/approve', { proposals_file: file, approved_file_ids: picked })
    if (out.status !== 'success') throw new Error(out.error || 'The approval was refused.')
    setChecked({})
    await preview(out)
  })

  const execute = () => act('execute', async () => {
    // A long batch outlives a normal request timeout; the activity bar
    // keeps reporting either way.
    const out = await post('/execute', { ...run.batch, execute: true }, 3600000)
    setRun(null)
    setConfirming(null)
    const changed = (out.executed || []).length
    const wrong = (out.verification || []).filter((v) => !v.ok)
    if (out.status === 'success') {
      const inUse = inUseLine(out.skipped)
      setNotice({
        bad: Boolean(inUse),
        text: changed ? plural(changed, 'file') + ' moved and checked in ' + placeName(out.place) + '.' : 'Nothing was changed.',
        lines: inUse ? [inUse] : [],
      })
      if (!changed) return
      host.notify({ kind: 'info', message: 'Organizer: ' + plural(changed, 'file') + ' organized.' })
      return
    }
    setNotice({
      bad: true,
      text: changed ? plural(changed, 'file') + ' changed before it stopped. ' + (out.error || '') : 'Nothing was changed. ' + (out.error || ''),
      lines: wrong.map(wrongLine),
    })
    host.notify({ kind: 'error', message: 'Organizer: the run did not finish cleanly.' })
  })

  const verify = () => act('verify', async () => {
    const out = await ctx.rest('/verify?log=' + encodeURIComponent(board.log_file), { timeoutMs: 600000 })
    if (out.status !== 'success') throw new Error(out.error || 'The check failed.')
    const wrong = (out.verification || []).filter((v) => !v.ok)
    setNotice({
      bad: wrong.length > 0,
      text: out.verified_ok + ' of ' + out.total + ' match ' + placeName(out.place) + ' right now.',
      lines: wrong.map(wrongLine),
    })
  })

  const previewUndo = () => act('undo', async () => {
    const out = await post('/rollback', { log_file: board.log_file })
    if (out.status !== 'success') throw new Error(out.error || 'The undo preview failed.')
    setConfirming(null)
    setUndo({ log_file: board.log_file, items: out.would_restore || [] })
  })

  const runUndo = () => act('undo', async () => {
    const out = await post('/rollback', { log_file: undo.log_file, execute: true }, 3600000)
    setUndo(null)
    setConfirming(null)
    const restored = (out.restored || []).length
    const problems = [...(out.missing || []), ...(out.failed || [])]
    setNotice({
      bad: out.status !== 'success' || problems.length > 0,
      text: plural(restored, 'file') + ' put back.' + (out.status !== 'success' ? ' ' + (out.error || '') : ''),
      lines: problems.map((p) => p.original_name + ': ' + p.reason),
    })
  })

  const scanDownloads = () => act('scan', async () => {
    const out = await post('/scan', { where: 'downloads' }, 60000)
    if (out.status !== 'success') throw new Error(out.error || 'The scan could not start.')
    setPinned(null)
    setRun(null)
  })

  const switchDemo = (on) => act('demo', async () => {
    const out = await post('/demo', { on }, 120000)
    if (out.status !== 'success') throw new Error(out.error || 'The demo could not be switched.')
    // Nothing picked or previewed in one place may carry over to the other.
    setChecked({})
    setPinned(null)
    setRun(null)
    setUndo(null)
    setConfirming(null)
  })

  // ------------------------------------------------------------ render

  // A page can be wide; the list reads best in one column.
  const column = { display: 'flex', flexDirection: 'column', gap: 10, maxWidth: 720, margin: '0 auto', width: '100%', boxSizing: 'border-box' }
  // The header and live progress stay put while the file list scrolls.
  const shell = (children, header) => jsxs('div', {
    style: { height: '100%', display: 'flex', flexDirection: 'column', color: 'var(--ui-text-primary)' },
    children: [
      header ? jsx('div', { style: { borderBottom: LINE }, children: jsx('div', { style: { ...column, padding: '12px 16px 10px' }, children: header }) }) : null,
      jsx('div', { style: { flex: 1, minHeight: 0, overflowY: 'auto' }, children: jsx('div', { style: { ...column, padding: '12px 16px' }, children }) }),
    ],
  })

  if (backend === 'loading') return shell(jsx(Text, { dim: true, children: 'Connecting…' }))

  if (backend === 'error' && !board) {
    return shell(jsxs(Box, {
      role: 'alert',
      children: [
        jsx(Text, { strong: true, children: 'The Organizer’s backend is off' }),
        jsx(Text, { children: 'This page and its backend are switched on separately. Turn on Hermes Organizer for this agent in Capabilities → Plugins, or add hermes-organizer to plugins.enabled in config.yaml, then restart the gateway.' }),
        jsx(Text, { dim: true, size: 11, children: backendError }),
        jsx(Buttons, { children: jsx(Button, { size: 'sm', variant: 'outline', onClick: load, children: 'Try again' }) }),
      ],
    }))
  }

  const counts = board.counts
  const scanning = Boolean(board.activity && board.activity.phase === 'running')
  const working = Boolean(busy) || board.busy
  const waitingCount = counts.proposed + counts.restored
  const doneCount = counts.verified + counts.moved
  // A batch approved earlier (in chat, or before a restart) and never run.
  const openBatch = !run && board.batches && board.batches[0]

  const groups = GROUPS.map((g) => {
    const items = rows.filter((r) => g.statuses.includes(r.status))
    if (!items.length) return null
    const canPick = g.key === 'waiting' && !board.look_only
    const title = g.key === 'waiting' && board.look_only ? 'Suggested names' : g.title
    return jsxs('section', {
      children: [
        jsx(Text, { strong: true, style: { paddingBottom: 4 }, children: title + ' (' + items.length + ')' }),
        ...items.map((f) => jsx(FileRow, {
          file: f,
          checked: Boolean(checked[f.file_id]),
          disabled: working,
          onToggle: canPick ? (id) => setChecked((c) => ({ ...c, [id]: !c[id] })) : null,
        }, f.file_id)),
      ],
    }, g.key)
  })

  const header = [
    jsxs('header', {
      children: [
        jsxs('div', {
          style: { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 6 },
          children: [
            jsx(Text, { strong: true, size: 14, children: 'Organizer' }),
            board.channel === 'demo' ? jsx(Badge, { variant: 'warn', children: 'Demo Drive, no real files' }) : null,
            board.demo ? jsx(Button, {
              size: 'sm', variant: 'outline', disabled: working, loading: busy === 'demo',
              onClick: () => switchDemo(false), children: 'Leave the demo',
            }) : null,
          ],
        }),
        file ? jsx(Text, { dim: true, size: 11, children: (board.channel === 'demo' ? 'Practice scan' : board.source || 'Scan') + (board.generated_at ? ', ' + when(board.generated_at) : '') }) : null,
      ],
    }, 'header'),

    backend === 'error' ? jsx(Box, {
      role: 'alert',
      children: jsx(Text, { children: 'Lost contact with the backend. Showing the last known state; retrying.' }),
    }, 'lost') : null,

    file ? jsxs('div', {
      style: { display: 'flex', gap: 6 },
      children: [
        jsx(Tile, { value: waitingCount, label: board.look_only ? 'suggested' : 'need your OK' }),
        jsx(Tile, { value: counts.approved, label: 'approved' }),
        jsx(Tile, { value: doneCount, label: 'done' }),
        jsx(Tile, { value: counts.review + counts.mismatch, label: 'need a look' }),
      ],
    }, 'tiles') : null,

    jsx(ActivityBar, { activity: board.activity }, 'activity'),
  ]

  return shell([
    notice ? jsxs(Box, {
      role: notice.bad ? 'alert' : 'status',
      children: [
        jsx(Text, { strong: true, children: notice.text }),
        ...(notice.lines || []).map((l, i) => jsx(Text, { size: 11, children: l }, 'l' + i)),
      ],
    }, 'notice') : null,

    run ? jsx(PlanCard, {
      plan: run.plan, busy: busy === 'execute', confirming: confirming === 'run',
      onAsk: () => setConfirming('run'),
      onConfirm: execute,
      onCancel: () => { setRun(null); setConfirming(null) },
    }, 'plan') : null,

    openBatch ? jsxs(Box, {
      children: [
        jsx(Text, { children: plural(openBatch.waiting, 'approved file') + ' waiting to be moved.' }),
        jsx(Buttons, {
          children: jsx(Button, {
            size: 'sm', disabled: working, loading: busy === 'preview',
            onClick: () => act('preview', () => preview(openBatch)), children: 'Preview the changes',
          }),
        }),
      ],
    }, 'open') : null,

    board.look_only ? jsx(Box, {
      children: jsx(Text, { children: 'These files can be looked at but not moved: ' + board.look_only + '. To move files, scan the folder they really live in.' }),
    }, 'look-only') : null,

    (board.not_read && board.not_read.length) || board.not_scanned ? jsx(Box, {
      children: jsxs('div', {
        children: [
          board.not_read && board.not_read.length ? jsx(Text, { children: board.not_read.length + ' file(s) were not looked at: ' + board.not_read.slice(0, 8).join(', ') + (board.not_read.length > 8 ? ', and more' : '') + '.' }) : null,
          board.not_scanned ? jsx(Text, { children: board.not_scanned + ' more file(s) were left for another scan, because this one had a limit.' }) : null,
        ],
      }),
    }, 'left-out') : null,

    selectable.length && !run ? jsxs('div', {
      style: { display: 'flex', flexDirection: 'column', gap: 4 },
      children: [
        jsx(Button, {
          size: 'sm', disabled: working || !picked.length, loading: busy === 'approve', onClick: approve,
          children: picked.length ? 'Approve ' + plural(picked.length, 'file') + ' and preview' : 'Tick the files you approve',
        }),
        jsx(Text, { dim: true, size: 11, children: 'Leave a file unticked to skip it. Approving does not move anything yet.' }),
      ],
    }, 'approve') : null,

    file && rows.length ? groups : scanning ? null : jsx(EmptyState, {
      title: file ? 'That scan found no files' : 'Nothing scanned yet',
      description: 'Scan Downloads below, or ask Hermes: “Scan this folder and propose names.” Google Drive folders work too. Suggestions show up here for your OK.',
    }, 'empty'),

    board.channel !== 'demo' && !scanning && !run ? jsxs(Box, {
      children: [
        jsx(Text, { children: 'Reads the 50 newest images and PDFs in Downloads, on the computer Hermes runs on. Nothing leaves it, and nothing moves until you say so.' }),
        jsx(Buttons, { children: jsx(Button, {
          size: 'sm', variant: file ? 'outline' : undefined, disabled: working, loading: busy === 'scan',
          onClick: scanDownloads, children: 'Scan my Downloads folder',
        }) }),
      ],
    }, 'scan') : null,

    !file && !scanning && board.channel !== 'demo' ? jsxs(Box, {
      children: [
        jsx(Text, { children: 'New here? Practice on 10 made-up images. No Google account, and your own files are not touched.' }),
        jsx(Buttons, { children: jsx(Button, {
          size: 'sm', variant: 'outline', disabled: working, loading: busy === 'demo',
          onClick: () => switchDemo(true), children: 'Try the demo',
        }) }),
      ],
    }, 'demo') : null,

    undo ? jsx(UndoCard, {
      items: undo.items, busy: busy === 'undo', confirming: confirming === 'undo',
      onAsk: () => setConfirming('undo'),
      onConfirm: runUndo,
      onCancel: () => { setUndo(null); setConfirming(null) },
    }, 'undo') : null,

    board.undoable && !undo ? jsxs(Buttons, {
      children: [
        jsx(Button, { size: 'sm', variant: 'outline', disabled: working, loading: busy === 'verify', onClick: verify, children: board.place === 'computer' ? 'Check the files' : 'Check against Drive' }),
        jsx(Button, { size: 'sm', variant: 'outline', disabled: working, loading: busy === 'undo', onClick: previewUndo, children: 'Undo…' }),
      ],
    }, 'after') : null,

    board.proposals_files.length > 1 ? jsxs('div', {
      style: { display: 'flex', flexDirection: 'column', gap: 3 },
      children: [
        jsx(Text, { dim: true, size: 11, children: 'Show scan' }),
        jsxs(Select, {
          value: pinned || NEWEST,
          disabled: working,
          onValueChange: (name) => { setPinned(name === NEWEST ? null : name); setRun(null) },
          children: [
            jsx(SelectTrigger, { 'aria-label': 'Show scan', style: { width: '100%' }, children: jsx(SelectValue, {}) }),
            jsxs(SelectContent, {
              children: [
                jsx(SelectItem, { value: NEWEST, children: 'Newest' }, NEWEST),
                ...board.proposals_files.slice().reverse().map((n) => jsx(SelectItem, { value: n, children: scanLabel(n) }, n)),
              ],
            }),
          ],
        }),
      ],
    }, 'scans') : null,
  ], header)
}

// How many Organizer pages are on screen (one, or two in a split).
let pagesOpen = 0

// A scan asked for in chat, or out loud, ends out of sight. Say so once,
// with a button to the page. Quiet while the page is open.
function announceScans(ctx) {
  let known
  ctx.socket('/events', (message) => {
    const latest = message && message.state && message.state.latest && message.state.latest.proposals
    const file = latest ? latest.file : null
    const isNew = known !== undefined && file && file !== known
    known = file
    if (!isNew || pagesOpen || !latest.summary || !latest.summary.actionable || latest.summary.look_only) return
    host.notify({
      kind: 'info',
      message: 'Organizer: ' + plural(latest.summary.actionable, 'new name') + ' waiting for your OK.',
      action: { label: 'Open', onClick: () => host.navigate(ROUTE) },
    })
  })
}

export default {
  id: PLUGIN_ID,
  name: 'Hermes Organizer',
  // The desktop half ships opt-in: it is listed in Capabilities →
  // Plugins but stays off until the user turns it on.
  defaultEnabled: false,
  register(ctx) {
    // A page in the left menu: it opens when clicked and takes no room
    // otherwise. Right-clicking the menu row opens it beside a chat.
    ctx.register({ id: 'page', area: ROUTES_AREA, data: { path: ROUTE }, render: () => jsx(OrganizerPage, { ctx }) })
    ctx.register({ id: 'nav', area: SIDEBAR_NAV_AREA, order: 87, data: { path: ROUTE, label: 'Organizer', codicon: 'folder-opened' } })
    ctx.register({
      id: 'open',
      area: PALETTE_AREA,
      data: { id: 'hermes-organizer.open', label: 'Open Organizer', keywords: ['files', 'rename', 'downloads', 'clean', 'undo'], run: () => host.navigate(ROUTE) },
    })
    announceScans(ctx)
  },
}
