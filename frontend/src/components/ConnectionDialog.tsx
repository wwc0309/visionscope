import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { Icon } from './Icon'

/** Native modal provides keyboard containment and Escape handling; token drafts are never persisted. */
export function ConnectionDialog({ open, busy, error, onConnect, onClose }: {
  open: boolean; busy: boolean; error: string
  onConnect: (token: string) => Promise<boolean>; onClose: () => void
}) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const [token, setToken] = useState('')

  useEffect(() => {
    if (open) dialogRef.current?.showModal()
    else { dialogRef.current?.close(); setToken('') }
  }, [open])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || !token.trim()) return
    const pending = onConnect(token)
    setToken('')
    if (await pending) onClose()
  }

  return <dialog ref={dialogRef} className="connection-dialog" aria-labelledby="connection-title"
    onCancel={onClose}>
    <div className="dialog-heading">
      <span className="icon-tile"><Icon name="plug" size={24} /></span>
      <button type="button" className="icon-button" aria-label="关闭连接窗口" onClick={onClose}>
        <Icon name="close" />
      </button>
    </div>
    <h2 id="connection-title">连接你的工作区</h2>
    <p className="muted">输入工作区访问令牌，读取已登记的文档。</p>
    <form onSubmit={submit}>
      <label htmlFor="workspace-token">工作区令牌</label>
      <input id="workspace-token" name="workspace-token" type="password" value={token}
        onChange={event => setToken(event.target.value)} placeholder="输入 Bearer 令牌" required
        autoComplete="off" autoCapitalize="off" spellCheck={false} autoFocus disabled={busy} />
      <p className="field-help">令牌仅在当前页面内存中使用，刷新页面后需要重新连接。</p>
      {error && <p role="alert" className="form-error">{error}</p>}
      <button type="submit" className="button button-primary" disabled={busy || !token.trim()}>
        {busy ? <><Icon name="refresh" className="spinning" />正在连接…</> : <><Icon name="plug" />连接工作区</>}
      </button>
    </form>
  </dialog>
}
