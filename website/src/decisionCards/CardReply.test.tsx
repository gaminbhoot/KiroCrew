/** A reply typed on a card: its box, what sends it, and what the words outlive. */
import { useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { DecisionCardBody } from './DecisionCardBody'
import { keepReplyDrafts, replyDraft } from './replyDraft'
import type { DecisionCard } from '../api/decisionCards'

vi.mock('../hooks/useReducedMotion', () => ({ useReducedMotion: () => true }))
const sendMode = { now: 'enter' }
vi.mock('../hooks/useComposerSendMode', () => ({ useComposerSendMode: () => sendMode.now }))

const CARD = {
  card_id: 'a'.repeat(32), open_id: 'o1', created_at: 't1', slot: 'member-ada', owner_kind: 'bot', owner_name: 'ada', kind: 'choose', title: 'Ship it?',
  answers: [{ id: 'a', label: 'Ship', send: 'Ship it', recommended: true }, { id: 'b', label: 'Wait', send: 'Wait' }, { id: 'c', label: 'Drop', send: 'Drop' }],
} as DecisionCard

const onAnswer = vi.fn()
function Body({ card = CARD }: { card?: DecisionCard }) {
  const [all, setAll] = useState(false)
  return <DecisionCardBody card={card} botName="Ada" titleId="t" evidenceNow all={all} onAll={setAll} onAnswer={onAnswer} />
}
const show = (card = CARD) => render(<QueryClientProvider client={new QueryClient()}><Body card={card} /></QueryClientProvider>)
const toggle = () => screen.getByRole('button', { name: 'Type a reply' })
const box = () => screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'Type a reply' })
const send = () => screen.getByRole('button', { name: 'Send' })
const picked = () => screen.getAllByRole('radio').filter(r => r.getAttribute('aria-checked') === 'true').map(r => r.textContent)

describe('a reply typed on a card', () => {
  beforeEach(() => { localStorage.clear(); onAnswer.mockReset(); sendMode.now = 'enter' })
  afterEach(() => { localStorage.clear() })

  it('opens with the cursor in it and no answer picked, and gives the pick back once closed, its words kept', async () => {
    const user = userEvent.setup()
    show()
    await user.click(screen.getByRole('radio', { name: 'Wait' }))
    await user.click(toggle())
    expect(box()).toHaveFocus()
    expect(toggle()).toHaveAttribute('aria-expanded', 'true')
    expect(picked()).toEqual([])
    await user.keyboard('Only Ann')
    await user.click(toggle())
    await waitFor(() => expect(screen.queryByRole('textbox')).toBeNull())
    expect(toggle()).toHaveFocus()
    expect(picked()).toEqual(['Wait'])
    await user.click(toggle())
    expect(box()).toHaveValue('Only Ann')
    expect(onAnswer).not.toHaveBeenCalled()
  })

  it('sends the words as they were typed, and nothing while they are blank', async () => {
    const user = userEvent.setup()
    show()
    await user.click(toggle())
    expect(send()).toBeDisabled()
    await user.keyboard('   {Enter}')
    expect(send()).toBeDisabled()
    expect(onAnswer).not.toHaveBeenCalled()
    await user.keyboard('Go{Shift>}{Enter}{/Shift}now ')
    await user.click(send())
    expect(onAnswer).toHaveBeenCalledExactlyOnceWith(CARD, '_typed', '   Go\nnow ')
  })

  it('sends at Return as the chat\'s own box does, and starts a new line where that one does', async () => {
    const user = userEvent.setup()
    // A phone, or the setting that sends at Ctrl+Return.
    sendMode.now = 'ctrl-enter'
    const { unmount } = show()
    await user.click(toggle())
    await user.keyboard('One{Enter}two')
    expect(box()).toHaveValue('One\ntwo')
    expect(onAnswer).not.toHaveBeenCalled()
    unmount()
    sendMode.now = 'enter'
    show()
    box().focus()
    await user.keyboard('{Enter}')
    expect(onAnswer).toHaveBeenCalledExactlyOnceWith(CARD, '_typed', 'One\ntwo')
  })

  it('does not send at the Return that picks a word while one is being composed', () => {
    show()
    fireEvent.click(toggle())
    fireEvent.compositionStart(box())
    fireEvent.change(box(), { target: { value: 'ni hao' } })
    fireEvent.keyDown(box(), { key: 'Enter', isComposing: true })
    fireEvent.keyDown(box(), { key: 'Enter', keyCode: 229 })
    // WebKit ends the composition first and sends the key after it.
    fireEvent.compositionEnd(box(), { data: '你好' })
    fireEvent.keyDown(box(), { key: 'Enter' })
    expect(onAnswer).not.toHaveBeenCalled()
    fireEvent.keyDown(document, { key: 'Escape', isComposing: true })
    expect(box()).toBeInTheDocument()
  })

  it('picks an answer pressed while it is open, and closes', async () => {
    show()
    fireEvent.click(toggle())
    fireEvent.change(box(), { target: { value: 'Hm' } })
    fireEvent.click(screen.getByRole('radio', { name: 'Wait' }))
    await waitFor(() => expect(screen.queryByRole('textbox')).toBeNull())
    fireEvent.click(screen.getByRole('button', { name: 'Wait' }))
    expect(onAnswer).toHaveBeenCalledExactlyOnceWith(CARD, 'b', 'Wait')
    expect(replyDraft(CARD).text).toBe('Hm')
  })

  it('is there again after a reload, for its own question only, and goes with its card', () => {
    const first = show()
    fireEvent.click(toggle())
    fireEvent.change(box(), { target: { value: 'Half a thou' } })
    first.unmount()
    // Back under a new open, it is the same question.
    const again = show({ ...CARD, open_id: 'o2' })
    expect(box()).toHaveValue('Half a thou')
    again.unmount()
    const next = { ...CARD, created_at: 't2' }
    show(next)
    expect(screen.queryByRole('textbox')).toBeNull()
    keepReplyDrafts([CARD])
    expect(replyDraft(CARD).text).toBe('Half a thou')
    keepReplyDrafts([next])
    expect(replyDraft(CARD).text).toBe('')
    expect(localStorage).toHaveLength(0)
  })
})
