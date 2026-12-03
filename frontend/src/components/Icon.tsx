import type { CSSProperties } from 'react'

const paths = {
  copy: 'M9 9h12v12H9ZM15 9V3H3v12h6',
  plus: 'M12 5v14M5 12h14',
  minus: 'M5 12h14',
  brand: 'M7 4h12l-6 12ZM4 8v12h12M20 16V4H9',
  file: 'M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8ZM14 2v6h6M8 13h8M8 17h5',
  image: 'M4 3h16a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1ZM3 17l6-6 4 4 3-3 5 5M8 7h.01',
  search: 'M21 21l-5-5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0',
  upload: 'M12 16V3M7 8l5-5 5 5M4 16v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4',
  refresh: 'M20 7v5h-5M4 17v-5h5M6.1 6.1a8 8 0 0 1 13.4 3M4.5 14.9a8 8 0 0 0 13.4 3',
  plug: 'M8 3v5M16 3v5M5 8h14M7 8v4a5 5 0 0 0 10 0V8M12 17v4',
  close: 'M6 6l12 12M6 18 18 6',
  layers: 'm12 3 10 5-10 5L2 8ZM2 12l10 5 10-5M2 16l10 5 10-5',
  focus: 'M8 3H3v5M16 3h5v5M3 16v5h5M21 16v5h-5M8 12h8M12 8v8',
  panel: 'M3 3h18v18H3ZM15 3v18',
  attach: 'm8 13 6-6a3 3 0 0 1 4 4l-8 8a5 5 0 0 1-7-7l9-9',
  send: 'm21 3-7 18-4-7-7-4ZM10 14 21 3',
  globe: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM3 12h18M12 3a20 20 0 0 1 0 18 20 20 0 0 1 0-18',
  check: 'm5 12 4 4L19 6',
  alert: 'M12 8v5M12 17h.01M10.3 3.9 1.8 18.6A1.6 1.6 0 0 0 3.2 21h17.6a1.6 1.6 0 0 0 1.4-2.4L13.7 3.9a2 2 0 0 0-3.4 0',
} as const

/** Small shared SVG vocabulary; decorative icons inherit their accessible label from the control. */
export function Icon({ name, size = 20, style, className = '' }: {
  name: keyof typeof paths; size?: number; style?: CSSProperties; className?: string
}) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none"
    stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"
    className={className} style={style}><path d={paths[name]} /></svg>
}
