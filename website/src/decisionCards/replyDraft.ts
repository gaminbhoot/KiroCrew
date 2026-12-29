/**
 * The replies typed on decision cards and not taken by the gateway yet, one per question, in this
 * browser. A draft outlives a closed tray, another card, a send that did not go out and a reload;
 * it goes when its card does (`keepReplyDrafts`) or when the gateway took the answer.
 */
import type { DecisionCard } from '../api/decisionCards'

export interface ReplyDraft {
  text: string
  /** The box stands open on the card. */
  open: boolean
}

const KEY = 'mc-decision-replies'

type Question = Pick<DecisionCard, 'card_id' | 'created_at' | 'open_id'>
/** One question, also when it is back under a new open (`sameQuestion`). */
const keyOf = (c: Question) => `${c.card_id}:${c.created_at ?? c.open_id ?? ''}`

function read(): Record<string, ReplyDraft> {
  try {
    const all: unknown = JSON.parse(localStorage.getItem(KEY) ?? '{}')
    return all && typeof all === 'object' && !Array.isArray(all) ? all as Record<string, ReplyDraft> : {}
  } catch {
    return {}
  }
}

function write(all: Record<string, ReplyDraft>): void {
  try {
    if (Object.keys(all).length) localStorage.setItem(KEY, JSON.stringify(all))
    else localStorage.removeItem(KEY)
  } catch { /* A full or blocked store: the box on screen still holds the words. */ }
}

export function replyDraft(card: Question): ReplyDraft {
  const d = read()[keyOf(card)]
  return typeof d?.text === 'string' ? { text: d.text, open: d.open === true } : { text: '', open: false }
}

export function saveReplyDraft(card: Question, draft: ReplyDraft): void {
  const all = read()
  if (draft.text || draft.open) all[keyOf(card)] = draft
  else delete all[keyOf(card)]
  write(all)
}

/** Lets go of every draft whose question is not in *cards*. */
export function keepReplyDrafts(cards: readonly Question[]): void {
  const all = read(), keep = new Set(cards.map(keyOf))
  const gone = Object.keys(all).filter(k => !keep.has(k))
  if (!gone.length) return
  for (const k of gone) delete all[k]
  write(all)
}
