/**
 * One decision card's answer on its way to its chat, in the background: the tray has let the
 * card go at the press, and nothing on the page waits for this.
 *
 * What may pass by itself (no network, no reply in time, a gateway that is busy, restarting or
 * still on another send of this card) is tried again for as long as the page is open, each
 * wait twice the one before, and at once when the network or the page comes back. The gateway
 * takes an answer once: a try whose reply was lost is told so by the next one (`already`).
 * What the gateway refuses ends it, and says how (`AnswerRefusal`).
 *
 * No answer is kept in the browser to be sent later: after a reload the gateway's list alone says
 * whether the card still waits, and words typed on it are a draft again (`replyDraft`).
 */
import type { QueryClient } from '@tanstack/react-query'
import { ApiError, apiErrorCode } from '../api/apiError'
import { api } from '../api/client'
import { DECISION_CARDS_QUERY_KEY, decisionCardsApi, sameQuestion, type DecisionCard, type DecisionCardList } from '../api/decisionCards'
import { withDeadline } from '../lib/withDeadline'
import { memberSlugOf } from './memberSlug'

/** How long one try may take: past the gateway's own waits for the chat's file (about 5 s). */
export const TRY_MS = 15_000
/** The wait before the second try, and the longest between two. */
export const RETRY_FIRST_MS = 1_000
export const RETRY_MOST_MS = 15_000

/** Why an answer did not go out: its card is over (withdrawn, expired, answered elsewhere), or the gateway will not take it. */
export type AnswerRefusal = 'over' | 'not_taken'

const OVER: ReadonlySet<string> = new Set(['decision_card_not_found', 'decision_card_answered'])

export function refusalOf(e: unknown): AnswerRefusal {
  return OVER.has(apiErrorCode(e)) ? 'over' : 'not_taken'
}

/** Whether the same send may go through a moment later. */
function passes(e: unknown): boolean {
  // Another send of this card is still out: it may yet be refused, or be this one's own first try.
  if (apiErrorCode(e) === 'decision_card_answering') return true
  if (!(e instanceof ApiError)) return true
  // Only signing in again gets past these.
  if (e.authRequired || e.edgeChallenge) return false
  return e.status >= 500 || e.status === 408 || e.status === 425 || e.status === 429
}

/** Waits *ms*, or less when the network is back or the page is looked at again. */
function pause(ms: number): Promise<void> {
  return new Promise(done => {
    const end = () => {
      clearTimeout(timer)
      window.removeEventListener('online', end)
      document.removeEventListener('visibilitychange', seen)
      done()
    }
    const seen = () => { if (document.visibilityState === 'visible') end() }
    const timer = setTimeout(end, ms)
    window.addEventListener('online', end)
    document.addEventListener('visibilitychange', seen)
  })
}

/** Send *answerId* for *card*, or the *typed* words, until the gateway took it; the card as the gateway last listed it. Throws the refusal that ends it. */
export async function deliverAnswer(
  queryClient: QueryClient,
  { card, answerId, typed, steer }: { card: DecisionCard; answerId: string; typed?: string; steer?: true | 'auto' },
): Promise<DecisionCard> {
  // An answer the gateway could not keep opens its card again under another `open_id`: the next try answers that one.
  const listed = () => queryClient.getQueryData<DecisionCardList>(DECISION_CARDS_QUERY_KEY)?.cards.find(c => sameQuestion(c, card))
  let now = card
  let threadOpened = false
  for (let wait = RETRY_FIRST_MS; ; wait = Math.min(wait * 2, RETRY_MOST_MS)) {
    now = listed() ?? now
    try {
      await withDeadline(TRY_MS, undefined, signal => decisionCardsApi.answer(now, answerId, steer, signal, typed))
      return now
    } catch (e) {
      const slug = memberSlugOf(card.slot)
      if (apiErrorCode(e) === 'card_target_invalid' && slug && !threadOpened) {
        // The gateway answers only into a thread it holds: the Bot's own is opened, as its chat page does.
        threadOpened = await api.memberThread(slug).then(() => true, (err: unknown) => { if (passes(err)) return false; throw err })
        if (threadOpened) continue
      } else if (apiErrorCode(e) === 'decision_card_not_found') {
        // Open again under a list not here yet, or over.
        await queryClient.invalidateQueries({ queryKey: DECISION_CARDS_QUERY_KEY })
        const again = listed()
        if (!again || again.open_id === now.open_id) throw e
        continue
      } else if (!passes(e)) throw e
    }
    await pause(wait)
  }
}
