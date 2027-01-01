import http from 'node:http'
import { readFileSync } from 'node:fs'
import { afterEach, describe, expect, it } from 'vitest'
import { handleMediaRequest, type MediaConnection } from '../src/main/mediaBridge'
import { getArtifactMediaUrl, getArtifactThumbnailUrl } from '../src/renderer/src/lib/api'

const servers: http.Server[] = []

afterEach(async () => {
  while (servers.length) {
    const server = servers.pop()!
    await new Promise<void>((resolve) => server.close(() => resolve()))
  }
})

function startServer(
  handler: (req: http.IncomingMessage, res: http.ServerResponse) => void
): Promise<{ baseUrl: string; server: http.Server }> {
  return new Promise((resolve) => {
    const server = http.createServer(handler)
    servers.push(server)
    server.listen(0, '127.0.0.1', () => {
      const address = server.address() as { port: number }
      resolve({ baseUrl: `http://127.0.0.1:${address.port}`, server })
    })
  })
}

describe('caelo-media protocol (Phase 3)', () => {
  it('builds a token-free artifact URL', () => {
    expect(getArtifactMediaUrl('abc_123')).toBe('caelo-media://artifact/abc_123')
    expect(getArtifactThumbnailUrl('abc_123')).toBe('caelo-media://thumbnail/abc_123')
  })

  it('forwards Range without buffering the body or calling Chromium net.fetch', () => {
    const protocolSource = readFileSync(new URL('../src/main/mediaProtocol.ts', import.meta.url), 'utf8')
    const bridgeSource = readFileSync(new URL('../src/main/mediaBridge.ts', import.meta.url), 'utf8')
    expect(protocolSource).not.toContain('net.fetch(')
    expect(bridgeSource).toContain("request.headers.get('range')")
    expect(bridgeSource).toContain('headers.Range = range')
    expect(bridgeSource).not.toContain('.blob()')
    expect(bridgeSource).not.toContain('net.fetch(')
  })

  it('serves new thumbnails and videos even while >6 video streams are paused mid-response', async () => {
    const openResponses: http.ServerResponse[] = []
    let closedCount = 0
    let seenRange: string | undefined
    let seenAuth: string | undefined

    const { baseUrl } = await startServer((req, res) => {
      if (req.url === '/artifacts/new_thumb/thumbnail') {
        seenAuth = req.headers.authorization
        const body = Buffer.from('WEBP_THUMB')
        res.writeHead(200, { 'Content-Type': 'image/webp', 'Content-Length': String(body.length) })
        res.end(body)
        return
      }
      if (req.url === '/artifacts/new_video/content') {
        seenRange = req.headers.range
        const body = Buffer.from('VIDEO_BYTES')
        res.writeHead(206, {
          'Content-Type': 'video/mp4',
          'Content-Length': String(body.length),
          'Content-Range': `bytes 0-${body.length - 1}/${body.length}`
        })
        res.end(body)
        return
      }
      // Simulate paused <video preload="metadata"> responses that send headers and
      // an initial chunk, then keep the HTTP/1.1 connection open until cancelled.
      res.writeHead(206, {
        'Content-Type': 'video/mp4',
        'Content-Length': '10485760',
        'Content-Range': 'bytes 0-10485759/10485760'
      })
      res.write(Buffer.alloc(1024, 1))
      openResponses.push(res)
      req.on('close', () => {
        closedCount += 1
      })
    })

    const conn: MediaConnection = { status: 'ready', baseUrl, token: 'secret-token' }

    // Hold 10 open video streams (well above Chromium's 6-connection-per-origin cap).
    const held = await Promise.all(
      Array.from({ length: 10 }, (_, index) =>
        handleMediaRequest(
          new Request(`caelo-media://artifact/paused_${index}`, { headers: { range: 'bytes=0-' } }),
          () => conn
        )
      )
    )
    expect(held.every((response) => response.status === 206)).toBe(true)

    // New image thumbnail and new video Range request must still succeed immediately.
    const thumbResponse = await handleMediaRequest(
      new Request('caelo-media://thumbnail/new_thumb'),
      () => conn
    )
    expect(thumbResponse.status).toBe(200)
    expect(thumbResponse.headers.get('content-type')).toBe('image/webp')
    expect(await thumbResponse.text()).toBe('WEBP_THUMB')
    expect(seenAuth).toBe('Bearer secret-token')

    const videoResponse = await handleMediaRequest(
      new Request('caelo-media://artifact/new_video', { headers: { range: 'bytes=0-' } }),
      () => conn
    )
    expect(videoResponse.status).toBe(206)
    expect(await videoResponse.text()).toBe('VIDEO_BYTES')
    expect(seenRange).toBe('bytes=0-')

    // Cancelling the paused streams must tear down the upstream sockets cleanly.
    await Promise.all(held.map((response) => response.body?.cancel()))
    await new Promise((resolve) => setTimeout(resolve, 50))
    for (const response of openResponses) response.end()
    expect(closedCount).toBe(10)
  })

  it('rejects invalid URLs and reports 503 when Caelo Core is not ready', async () => {
    const bad = await handleMediaRequest(new Request('caelo-media://other/abc'), () => ({
      status: 'ready',
      baseUrl: 'http://127.0.0.1:1',
      token: 't'
    }))
    expect(bad.status).toBe(400)

    const notReady = await handleMediaRequest(new Request('caelo-media://thumbnail/abc'), () => ({
      status: 'starting'
    }))
    expect(notReady.status).toBe(503)
  })
})
