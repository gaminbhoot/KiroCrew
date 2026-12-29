import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { act, render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { ApiError } from '../api/apiError'

const get = vi.fn((_url: string) => Promise.resolve(new Response(JSON.stringify({ epoch: 1, seq: 0, cards: [] }))))
const post = vi.fn((_url: string, _body: object, _signal: AbortSignal) => Promise.resolve(new Response('{}')))
vi.mock('../api/apiTransport', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/apiTransport')>()),
  apiTransport: {
    get: (url: string) => get(url),
    getWithSignal: (url: string) => get(url),
    postWithSignal: (url: string, body: object, signal: AbortSignal) => post(url, body, signal),
    j: async (r: Response) => {
      if (r.status >= 400) throw new ApiError(r.status, 'refused', await r.text())
      return r.json()
    },
  },
}))
vi.mock('../hooks/usePreviewFlag', () => ({ usePreviewFlag: () => true }))
vi.mock('../hooks/usePreviewFlagServerSync', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/usePreviewFlagServerSync')>()),
  whenPreviewFlagSaved: () => Promise.resolve(),
}))

import { useDecisionCards } from './useDecisionCards'
import { RETRY_FIRST_MS, RETRY_MOST_MS, TRY_MS } from './deliverAnswer'
import { writeDecisionCards, type DecisionCard } from '../api/decisionCards'
import { store } from '../store'

function card(id: string, openId = 'open-1'): DecisionCard {
  return {
    card_id: id.repeat(32), open_id: openId, slot: 'member-ada', owner_kind: 'bot', owner_name: 'ada', created_at: '2030-01-01T00:00:00Z',
    kind: 'choose', title: id, subtitle: '', answers: [{ id: 'go', label: 'Go', send: 'Go' }],
  }
}
const A = card('a'), B = card('b'), C = card('c')
const list = (cards: DecisionCard[], seq: number) => ({ epoch: 1, seq, cards })
const gateway = (cards: DecisionCard[], seq: number) => get.mockImplementation(() => Promise.resolve(new Response(JSON.stringify(list(cards, seq)))))

/** Each send, open until the test settles it. */
interface Send { card: string; open: string; ok: () => Promise<void>; refuse: (code: string, status: number) => Promise<void>; drop: () => Promise<void> }
let sends: Send[] = []
const tick = (ms = 0) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

/** Mounts the hook; every render lands in *frames*: the titles of the cards it lists. */
async function mount(cards: DecisionCard[], qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  gateway(cards, 1)
  const frames: string[] = [], sent: string[] = []
  const hook: { current: ReturnType<typeof useDecisionCards> | null } = { current: null }
  function Probe() {
    const h = useDecisionCards(s => { sent.push(s.card.title) })
    hook.current = h
    frames.push(h.cards.map(c => c.title).join(''))
    return null
  }
  const r = render(<Provider store={store}><QueryClientProvider client={qc}><Probe /></QueryClientProvider></Provider>)
  await tick(10)
  const press = (c: DecisionCard) => { let took = false; act(() => { took = hook.current!.answer(c, 'go', 'Go') }); return took }
  return { qc, frames, sent, press, now: () => frames.at(-1), hook: () => hook.current!, ...r }
}

describe('an answer on its way', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    sends = []
    get.mockClear()
    post.mockReset()
    post.mockImplementation((_u, b, signal) => new Promise((ok, no) => {
      const d = (b as { decision: { card_id: string; open_id: string } }).decision
      signal.addEventListener('abort', () => no(signal.reason as Error))
      sends.push({
        card: d.card_id[0], open: d.open_id,
        ok: async () => { ok(new Response('{}')); await tick() },
        refuse: async (code, status) => { ok(new Response(JSON.stringify({ code }), { status })); await tick() },
        drop: async () => { no(new TypeError('Failed to fetch')); await tick() },
      })
    }))
  })
  afterEach(() => { vi.useRealTimers() })

  it('names what a typed reply reads, and leaves an answer of the Bot to the card', async () => {
    const m = await mount([A, B])
    m.press(A)
    act(() => { m.hook().answer(B, '_typed', 'Ask me Monday') })
    await tick()
    expect(post.mock.calls.map(([, b]) => (b as { message: string }).message)).toEqual(['', 'Ask me Monday'])
  })

  it('takes each card away at its press, with no wait for the gateway or for the send before it', async () => {
    const m = await mount([A, B, C])
    expect(m.press(A)).toBe(true)
    expect(m.now()).toBe('bc')
    expect(m.sent).toEqual(['a'])
    m.press(B)
    expect(m.now()).toBe('c')
    expect(m.press(B)).toBe(false)
    await tick()
    expect(sends.map(s => s.card)).toEqual(['a', 'b'])
    // The second is in while the first still waits.
    await sends[1].ok()
    expect(m.now()).toBe('c')
    await sends[0].ok()
    expect(m.now()).toBe('c')
    expect(m.sent).toEqual(['a', 'b'])
    expect(m.hook().refused).toBeNull()
  })

  it('never shows it again, not for one frame, when lists that still hold it come before and after it is in', async () => {
    const m = await mount([A, B])
    m.press(A)
    await tick()
    const from = m.frames.length
    act(() => writeDecisionCards(m.qc, list([A, B], 2)))
    await sends[0].ok()
    // Read before the gateway took the answer, and here only now.
    act(() => writeDecisionCards(m.qc, list([A, B], 3)))
    await tick()
    expect(new Set(m.frames.slice(from))).toEqual(new Set(['b']))
    // Cancelled out of the Bot's queue, the gateway opens it again: that one shows.
    act(() => writeDecisionCards(m.qc, list([card('a', 'open-2'), B], 4)))
    await tick()
    expect(m.now()).toBe('ab')
  })

  it('tries again by itself, waiting longer each time, and at once when the network is back', async () => {
    const m = await mount([A, B])
    m.press(A)
    await tick()
    let n = 1
    for (let wait = RETRY_FIRST_MS; n < 7; wait = Math.min(wait * 2, RETRY_MOST_MS), n++) {
      await sends[n - 1].drop()
      await tick(wait - 1)
      expect(sends).toHaveLength(n)
      await tick(1)
      expect(sends).toHaveLength(n + 1)
    }
    await sends[n - 1].drop()
    act(() => { window.dispatchEvent(new Event('online')) })
    await tick()
    expect(sends).toHaveLength(n + 1)
    expect(m.now()).toBe('b')
    expect(m.hook().refused).toBeNull()
    await sends[n].ok()
    await tick(RETRY_MOST_MS * 2)
    expect(sends).toHaveLength(n + 1)
    expect(m.now()).toBe('b')
  })

  it.each([['a server error', 'checkpoint_failed', 503], ['a send of it still running', 'decision_card_answering', 409], ['too many requests', '', 429]])('tries again after %s', async (_n, code, status) => {
    const m = await mount([A, B])
    m.press(A)
    await tick()
    await sends[0].refuse(code, status)
    await tick(RETRY_FIRST_MS)
    expect(sends).toHaveLength(2)
    expect(m.now()).toBe('b')
  })

  it('gives up a try with no reply in time, and the next one answers the card\'s new open', async () => {
    const m = await mount([A, B])
    m.press(A)
    await tick()
    await tick(TRY_MS)
    // The gateway could not keep the first try, so it opened the same question again.
    act(() => writeDecisionCards(m.qc, list([card('a', 'open-2'), B], 2)))
    await tick(RETRY_FIRST_MS)
    expect(sends.map(s => s.open)).toEqual(['open-1', 'open-2'])
    expect(m.now()).toBe('b')
    await sends[1].ok()
    act(() => writeDecisionCards(m.qc, list([card('a', 'open-2'), B], 3)))
    await tick()
    expect(m.now()).toBe('b')
  })

  it('asks for the list when the open it answered is gone, and answers the new one', async () => {
    const m = await mount([A, B])
    m.press(A)
    await tick()
    gateway([card('a', 'open-2'), B], 2)
    await sends[0].refuse('decision_card_not_found', 404)
    await tick()
    expect(sends.map(s => s.open)).toEqual(['open-1', 'open-2'])
    expect(m.now()).toBe('b')
  })

  it.each([['decision_card_not_found', 404], ['decision_card_answered', 409]])('leaves a card that is over away, with nothing said (%s)', async (code, status) => {
    const m = await mount([A, B])
    m.press(A)
    await tick()
    await sends[0].refuse(code, status)
    await tick(RETRY_MOST_MS)
    expect(sends).toHaveLength(1)
    expect(m.now()).toBe('b')
    expect(m.hook().refused).toBeNull()
  })

  it.each([['card_send_forbidden', 403], ['decision_answer_invalid', 400]])('brings the card back with its answer when the gateway will not take it (%s)', async (code, status) => {
    const m = await mount([A, B])
    m.press(A)
    await tick()
    await sends[0].refuse(code, status)
    await tick(RETRY_MOST_MS)
    expect(sends).toHaveLength(1)
    expect(m.now()).toBe('ab')
    expect(m.hook().refused).toEqual(A)
    expect(m.hook().pressed(A)).toBe('go')
    expect(m.press(A)).toBe(true)
    expect(m.hook().refused).toBeNull()
  })

  it('shows a new question under the id of one still on its way, ready to answer, and says nothing of the old one', async () => {
    const m = await mount([A])
    m.press(A)
    await tick()
    const next = { ...card('a', 'open-2'), created_at: '2030-01-01T00:09:00Z' }
    act(() => writeDecisionCards(m.qc, list([next], 2)))
    await tick()
    expect(m.now()).toBe('a')
    gateway([next], 3)
    await sends[0].refuse('card_send_forbidden', 403)
    expect(m.hook().refused).toBeNull()
    expect(m.press(next)).toBe(true)
    expect(m.now()).toBe('')
  })

  it('a tray that mounts again finds the send: the card stays away and is not sent twice', async () => {
    const m = await mount([A, B])
    m.press(A)
    await tick()
    m.unmount()
    const again = await mount([A, B], m.qc)
    expect(new Set(again.frames)).toEqual(new Set(['b']))
    expect(again.press(A)).toBe(false)
    await sends[0].ok()
    expect(again.now()).toBe('b')
    expect(again.sent).toEqual([])
  })
})
