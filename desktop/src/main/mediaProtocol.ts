import { protocol } from 'electron'
import { handleMediaRequest, type MediaConnection } from './mediaBridge'

export type { MediaConnection }

protocol.registerSchemesAsPrivileged([
  { scheme: 'caelo-media', privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true } },
  { scheme: 'caelo-reference', privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true } }
])

/** Chroniony most strumieniowy do artefaktów. Przekazuje Range bez buforowania body
 *  i omija 6-połączeniowy limit puli Chromium `net.fetch` dla pętli zwrotnej. */
export function registerMediaProtocol(getConnection: () => MediaConnection): void {
  protocol.handle('caelo-media', (request) => handleMediaRequest(request, getConnection))
}
