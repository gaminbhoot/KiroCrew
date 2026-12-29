/**
 * The bin beside Minimize: the owner will not answer the open card. It stands in the tray's own line, never
 * on the card, and is there only while a card is open.
 *
 * The first press asks (`useAsked`): the key turns red, says so where its line has room for words, and a red
 * line stands round the card it means. The second press sends `DECLINED_ANSWER_ID` as any answer goes. A press
 * anywhere else, another card and `ASK_MS` take the question back.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Trash2 } from 'lucide-react'
import { Btn } from '../../components/ui'
import type { DecisionCard } from '../../api/decisionCards'
import { ASK_AGAIN_MS, ASK_MS, CARD_GLYPH_PX } from './constants'
import { ASKED_KEY, askTurn, CARD_BUTTON, TRAY_BUTTON } from './trayPaint'

const KEY = 'decision-card-decline'
/** Beside the bin and its words once it asks, and between the two (`gap-1.5`). */
const ASKED_PAD = 12
const WORDS_GAP = 6

export interface Asked {
  /** The key has been pressed once for the open card. */
  on: boolean
  ask: () => void
  stop: () => void
  /** Whether a press now is a second one, and not the tail of the first (a double tap). */
  again: () => boolean
}

/** Whether the owner was asked about *question*, the open card's, a moment ago. */
export function useAsked(question: string | null): Asked {
  const [of, setOf] = useState<string | null>(null)
  const at = useRef(0)
  const on = of !== null && of === question
  const stop = useCallback(() => setOf(null), [])
  const ask = useCallback(() => { at.current = performance.now(); setOf(question) }, [question])
  const again = useCallback(() => performance.now() - at.current >= ASK_AGAIN_MS, [])
  useEffect(() => {
    if (!on) { setOf(null); return }
    const late = setTimeout(stop, ASK_MS)
    const press = (e: PointerEvent) => { if (!(e.target instanceof Element && e.target.closest(`[data-testid=${KEY}]`))) stop() }
    document.addEventListener('pointerdown', press, true)
    return () => { clearTimeout(late); document.removeEventListener('pointerdown', press, true) }
  }, [on, stop])
  return { on, ask, stop, again }
}

export interface DeclineKeyProps {
  card: DecisionCard
  asked: Asked
  /** Where it stands: a phone's pill, the line under a tablet's cards, or the tray's own column, which has no room for words. */
  place: 'phone' | 'card' | 'tray'
  reduced: boolean
  /** Whether the open card stands still, so a press means it. */
  still: () => boolean
  onDecline: (card: DecisionCard, label: string) => void
}

export function DeclineKey({ card, asked, place, reduced, still, onDecline }: DeclineKeyProps) {
  const { t } = useTranslation()
  const words = asked.on ? t('decisionCards.decline_sure') : t('decisionCards.decline')
  const [width, glyph] = place === 'phone' ? [44, CARD_GLYPH_PX] : [26, 14]
  const say = useRef<HTMLSpanElement>(null)
  /** The key's width with its words, measured at the press: a width goes smoothly only from one number to another. */
  const [wide, setWide] = useState(0)
  const press = () => {
    if (!still()) return
    if (!asked.on) {
      if (say.current) setWide(2 * ASKED_PAD + glyph + WORDS_GAP + (parseFloat(getComputedStyle(say.current).width) || 0))
      asked.ask()
      return
    }
    if (!asked.again()) return
    asked.stop()
    onDecline(card, t('decisionCards.decline'))
  }
  return (
    <>
      <Btn
        aria-label={`${words}: ${card.title}`}
        title={words}
        data-testid={KEY}
        data-tray-control=""
        data-asked={asked.on || undefined}
        // A key held down presses once.
        onKeyDown={e => { if (e.repeat) e.preventDefault() }}
        onBlur={asked.stop}
        onClick={press}
        className={`${place === 'phone' ? CARD_BUTTON : TRAY_BUTTON} ${asked.on ? ASKED_KEY : ''}`}
        style={{ width: wide && asked.on ? wide : undefined, transition: askTurn(reduced, 'width', 'background-color', 'color') }}
      >
        {/* Laid out whole at all times and cut by the key as it widens, so no word is squeezed or wraps. */}
        <span className="absolute inset-0 overflow-hidden rounded-[inherit]">
          {/* A layer of its own: a mouse that the narrowing key slips from under changes the key's own colour, not how the red goes. */}
          <span className={`absolute inset-0 ${asked.on ? 'bg-danger' : 'bg-transparent'}`} style={{ transition: askTurn(reduced, 'background-color') }} />
          <span className="absolute inset-y-0 flex items-center gap-1.5" style={{ left: asked.on && place !== 'tray' ? ASKED_PAD : (width - glyph) / 2, transition: askTurn(reduced, 'left') }}>
            <Trash2 size={glyph} aria-hidden className="shrink-0" />
            {place !== 'tray' && <span ref={say} aria-hidden className={`whitespace-nowrap font-semibold ${asked.on ? 'text-danger-fg' : 'text-transparent'}`} style={{ transition: askTurn(reduced, 'color') }}>{t('decisionCards.decline_sure')}</span>}
          </span>
        </span>
      </Btn>
      <span className="sr-only" role="status">{asked.on ? t('decisionCards.decline_said', { title: card.title }) : ''}</span>
    </>
  )
}
