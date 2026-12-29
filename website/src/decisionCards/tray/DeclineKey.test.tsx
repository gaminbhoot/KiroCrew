/** The bin: it asks at the first press, sends at the second, and takes its question back by itself. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import type { DecisionCard } from '../../api/decisionCards'
import { ASK_AGAIN_MS, ASK_MS, ASK_TURN_MS } from './constants'
import { DeclineKey, useAsked } from './DeclineKey'

const card = (n: number) => ({ card_id: String(n), title: `Card ${n}`, answers: [] }) as unknown as DecisionCard
const onDecline = vi.fn()

function Tray({ n, stands, reduced = true }: { n: number; stands: boolean; reduced?: boolean }) {
  const asked = useAsked(String(n))
  return <DeclineKey card={card(n)} asked={asked} place="phone" reduced={reduced} still={() => stands} onDecline={onDecline} />
}
const mount = (stands = true) => renderWithProviders(<Tray n={1} stands={stands} />)
const key = () => screen.getByTestId('decision-card-decline')
const isAsking = () => key().hasAttribute('data-asked')
const later = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })

describe('the bin', () => {
  beforeEach(() => { onDecline.mockReset(); vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('asks in words, on the key and to a screen reader, and sends only at a second press', () => {
    mount()
    expect(key()).toHaveAccessibleName("Won't answer: Card 1")
    fireEvent.click(key())
    expect(key()).toHaveAccessibleName('Leave unanswered: Card 1')
    expect(key()).toHaveAttribute('title', 'Leave unanswered')
    expect(key()).toHaveTextContent('Leave unanswered')
    expect(screen.getByRole('status')).toHaveTextContent('Press again to leave “Card 1” unanswered.')
    expect(onDecline).not.toHaveBeenCalled()
    later(ASK_AGAIN_MS)
    fireEvent.click(key())
    expect(onDecline).toHaveBeenCalledExactlyOnceWith(card(1), "Won't answer")
    expect(isAsking()).toBe(false)
  })

  it('takes a double tap for one press', () => {
    mount()
    fireEvent.click(key())
    later(ASK_AGAIN_MS - 1)
    fireEvent.click(key())
    expect(onDecline).not.toHaveBeenCalled()
    expect(isAsking()).toBe(true)
  })

  it.each<[string, (show: (n: number) => void) => void]>([
    ['a few seconds', () => later(ASK_MS)],
    ['a press elsewhere', () => { fireEvent.pointerDown(document.body) }],
    ['the focus going on', () => { fireEvent.blur(key()) }],
    ['another card', show => show(2)],
  ])('takes its question back after %s', (_, happens) => {
    const { rerender } = mount()
    fireEvent.click(key())
    expect(isAsking()).toBe(true)
    happens(n => rerender(<Tray n={n} stands />))
    expect(isAsking()).toBe(false)
    later(ASK_AGAIN_MS)
    fireEvent.click(key())
    expect(onDecline).not.toHaveBeenCalled()
  })

  it('is one key that turns, both ways, from one number of px to another, and at once under reduced motion', () => {
    const { rerender } = renderWithProviders(<Tray n={1} stands reduced={false} />)
    const el = key(), words = screen.getByText('Leave unanswered')
    const turn = ['width', 'background-color', 'color'].map(p => `${p} ${ASK_TURN_MS}ms cubic-bezier(0.32, 0, 0.24, 1)`).join(', ')
    expect(ASK_TURN_MS).toBeLessThan(ASK_AGAIN_MS)
    expect([el.style.transition, el.style.width, words.classList.contains('text-transparent')]).toEqual([turn, '', true])
    fireEvent.click(el)
    expect(el.style.width).toMatch(/^\d+(\.\d+)?px$/)
    expect(words).toHaveClass('text-danger-fg')
    later(ASK_MS)
    expect([key() === el, screen.getByText('Leave unanswered') === words]).toEqual([true, true])
    expect([el.style.transition, el.style.width, words.classList.contains('text-transparent')]).toEqual([turn, '', true])
    rerender(<Tray n={1} stands />)
    expect([el.style.transition, words.style.transition]).toEqual(['none', 'none'])
  })

  it('does not count on a card that still moves', () => {
    mount(false)
    fireEvent.click(key())
    expect(isAsking()).toBe(false)
  })
})
