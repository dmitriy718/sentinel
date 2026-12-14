/** Minimal WebSocket double for live-view tests. */
export class FakeSocket {
  static instances: FakeSocket[] = []
  readyState = 0
  binaryType = 'blob'
  sent: string[] = []
  onmessage: ((event: MessageEvent) => void) | null = null
  onclose: ((event: CloseEvent) => void) | null = null
  closedWith: number | null = null

  url: string

  constructor(url: string) {
    this.url = url
    FakeSocket.instances.push(this)
  }

  send(data: string) {
    this.sent.push(data)
  }

  close(code = 1000) {
    this.closedWith = code
    this.readyState = 3
  }

  open() {
    this.readyState = 1
  }

  message(data: unknown) {
    this.onmessage?.({ data: typeof data === 'string' || data instanceof ArrayBuffer ? data : JSON.stringify(data) } as MessageEvent)
  }

  serverClose(code: number) {
    this.readyState = 3
    this.onclose?.({ code } as CloseEvent)
  }
}

export function frame(seq: number, ts: number): ArrayBuffer {
  const buffer = new ArrayBuffer(20)
  const view = new DataView(buffer)
  view.setBigUint64(0, BigInt(seq), true)
  view.setFloat64(8, ts, true)
  return buffer
}

