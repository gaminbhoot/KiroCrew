/**
 * The panel's side of `open_in_app`: it asks the app to show the session or
 * place the gateway named (`desktopAgentAPI.openInApp`) and answers the gateway whether it showed.
 * It draws nothing; the agent says what it opened in its reply.
 */
import { useEffect } from 'react'
import { api } from '../../api/client'
import { desktopAgentBridge } from '../../hooks/useDesktopAgent'
import { listenDesktopAgentOpen, type DesktopAgentOpenRequest } from '../../hooks/useWebSocket'
import { shellTookLive } from './useDesktopAgentPanel'

/** Show *request* in the app: whether it showed, or null where this page is not the
 *  panel (a browser tab, or another window of the app) or the request is over, so there
 *  is no answer to give. */
async function openRequested(request: DesktopAgentOpenRequest): Promise<boolean | null> {
  const bridge = desktopAgentBridge()
  const { id, route, expiresAt } = request
  if (!bridge || Date.now() >= expiresAt) return null
  try {
    if (request.run) {
      const { enabled, offered } = await bridge.getConfig()
      // The app holds the run from this report on, as before a request of the person's. It
      // refuses the report of a page that is not the panel, which then gives no answer.
      return enabled && offered ? (await shellTookLive(bridge, false, true)) || null : false
    }
    const shown = await bridge.openInApp?.({ id, route, expiresAt })
    return shown === null ? null : shown === true
  } catch {
    return false
  }
}

/** While the panel is mounted, take each open request and answer it. The first answer
 *  settles the open, so only the panel gives one. A failed answer is dropped: the
 *  gateway reads its silence as no answer. */
export function useDesktopAgentOpen(): void {
  useEffect(() => listenDesktopAgentOpen((request) => {
    void openRequested(request)
      .then((opened) => (opened === null ? undefined : api.desktopAgentOpened(request.id, opened)))
      .catch(() => {})
  }), [])
}
