import http from 'node:http'
import https from 'node:https'

export interface MediaConnection {
  status: string
  baseUrl?: string
  token?: string
}

const HOP_BY_HOP_HEADERS = new Set([
  'connection',
  'keep-alive',
  'proxy-authenticate',
  'proxy-authorization',
  'proxy-connection',
  'te',
  'trailer',
  'transfer-encoding',
  'upgrade'
])

const NULL_BODY_STATUSES = new Set([204, 205, 304])

/**
 * Dedicated Node HTTP agent with no 6-socket-per-origin browser cap.
 *
 * Chromium's `net.fetch` shares a 6-connection HTTP/1.1 pool per host:port.
 * Paused `<video preload="metadata">` streams hold open-ended `Range: bytes=0-`
 * responses open while waiting for playback; once 6 videos pause on `127.0.0.1`,
 * `net.fetch` stalls every subsequent `caelo-media://thumbnail/...` and
 * `caelo-media://artifact/...` request indefinitely.
 */
const mediaHttpAgent = new http.Agent({
  keepAlive: true,
  maxSockets: Infinity,
  maxFreeSockets: 32
})

const mediaHttpsAgent = new https.Agent({
  keepAlive: true,
  maxSockets: Infinity,
  maxFreeSockets: 32
})

function copyResponseHeaders(raw: http.IncomingHttpHeaders): Headers {
  const headers = new Headers()
  for (const [key, value] of Object.entries(raw)) {
    if (value === undefined || HOP_BY_HOP_HEADERS.has(key.toLowerCase())) continue
    if (Array.isArray(value)) {
      for (const item of value) headers.append(key, item)
    } else {
      headers.set(key, value)
    }
  }
  return headers
}

/**
 * Streams a media response from the local sidecar over Node HTTP/HTTPS without
 * buffering the body, forwarding `Range` and tearing down the upstream socket
 * immediately when the consumer cancels or aborts.
 */
export function streamCoreMedia(
  targetUrl: string,
  headers: Record<string, string>,
  signal?: AbortSignal
): Promise<Response> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new Error('Media request aborted'))
      return
    }

    const parsed = new URL(targetUrl)
    const isHttps = parsed.protocol === 'https:'
    const transport = isHttps ? https : http
    const agent = isHttps ? mediaHttpsAgent : mediaHttpAgent

    let settled = false
    let closed = false

    const req = transport.request(parsed, { method: 'GET', headers, agent })

    const cleanupSignal = (): void => {
      if (signal) signal.removeEventListener('abort', onAbort)
    }

    const onAbort = (): void => {
      closed = true
      cleanupSignal()
      req.destroy()
      if (!settled) {
        settled = true
        reject(new Error('Media request aborted'))
      }
    }

    if (signal) signal.addEventListener('abort', onAbort, { once: true })

    req.on('error', (error) => {
      cleanupSignal()
      if (!settled) {
        settled = true
        reject(error)
      }
    })

    req.on('response', (res) => {
      const status = res.statusCode ?? 502
      const responseHeaders = copyResponseHeaders(res.headers)

      if (NULL_BODY_STATUSES.has(status)) {
        closed = true
        cleanupSignal()
        res.resume()
        if (!settled) {
          settled = true
          resolve(new Response(null, { status, headers: responseHeaders }))
        }
        return
      }

      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          res.on('data', (chunk: Buffer) => {
            if (closed) return
            try {
              controller.enqueue(new Uint8Array(chunk.buffer, chunk.byteOffset, chunk.byteLength))
              if (controller.desiredSize !== null && controller.desiredSize <= 0) {
                res.pause()
              }
            } catch {
              closed = true
              cleanupSignal()
              req.destroy()
              res.destroy()
            }
          })
          res.on('end', () => {
            if (closed) return
            closed = true
            cleanupSignal()
            try {
              controller.close()
            } catch {
              /* stream already closed */
            }
          })
          res.on('error', (error) => {
            if (closed) return
            closed = true
            cleanupSignal()
            try {
              controller.error(error)
            } catch {
              /* stream already closed */
            }
          })
          res.on('close', () => {
            if (closed) return
            closed = true
            cleanupSignal()
            if (!res.complete) {
              try {
                controller.error(new Error('Media stream closed prematurely'))
              } catch {
                /* stream already closed */
              }
            }
          })
        },
        pull() {
          if (!closed) res.resume()
        },
        cancel() {
          if (closed) return
          closed = true
          cleanupSignal()
          req.destroy()
          res.destroy()
        }
      })

      if (!settled) {
        settled = true
        resolve(new Response(stream, { status, headers: responseHeaders }))
      }
    })

    req.end()
  })
}

/** Handles `caelo-media://artifact/<id>` and `caelo-media://thumbnail/<id>`. */
export async function handleMediaRequest(
  request: Request,
  getConnection: () => MediaConnection
): Promise<Response> {
  try {
    const url = new URL(request.url)
    const artifactId = url.pathname.replace(/^\//, '')
    if (
      !['artifact', 'thumbnail'].includes(url.hostname) ||
      !/^[A-Za-z0-9_-]{1,128}$/.test(artifactId)
    ) {
      return new Response('Invalid media URL', { status: 400 })
    }
    const connection = getConnection()
    if (connection.status !== 'ready' || !connection.baseUrl || !connection.token) {
      return new Response('Caelo Core is not ready', { status: 503 })
    }
    const headers: Record<string, string> = {
      Authorization: `Bearer ${connection.token}`
    }
    const range = request.headers.get('range')
    if (range) headers.Range = range
    const resource = url.hostname === 'thumbnail' ? 'thumbnail' : 'content'
    return await streamCoreMedia(
      `${connection.baseUrl}/artifacts/${encodeURIComponent(artifactId)}/${resource}`,
      headers,
      request.signal
    )
  } catch {
    return new Response('Media unavailable', { status: 502 })
  }
}
