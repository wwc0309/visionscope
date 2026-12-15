import { Fragment, type ReactNode } from 'react'

interface MarkdownTextProps {
  text: string
  referenceIndices: ReadonlyMap<string, number>
  onSelectCitation: (index: number) => void
}

function splitTableRow(line: string): { cells: string[]; trailing: string } {
  let raw = line.trim()
  let trailing = ''
  const trailingMatch = raw.match(/\|\s*((?:\[[^\]\n]+\]\s*)+)$/)
  if (trailingMatch) {
    trailing = trailingMatch[1].trim()
    raw = raw.slice(0, raw.length - trailingMatch[1].length).trimEnd()
  }
  const trimmed = raw.replace(/^\|/, '').replace(/\|$/, '')
  return { cells: trimmed.split('|').map(cell => cell.trim()), trailing }
}

function isTableSeparator(line: string): boolean {
  const trimmed = line.trim()
  if (!trimmed.includes('|')) return false
  const { cells } = splitTableRow(trimmed)
  return cells.length > 0 && cells.every(cell => /^:?-{3,}:?$/.test(cell))
}

function isTableHeader(lines: string[], index: number): boolean {
  if (index + 1 >= lines.length) return false
  return lines[index].includes('|') && isTableSeparator(lines[index + 1])
}

function isHeading(line: string): boolean {
  return /^#{1,4}\s+/.test(line)
}

function isUnorderedItem(line: string): boolean {
  return /^\s*[-*]\s+/.test(line)
}

function isOrderedItem(line: string): boolean {
  return /^\s*\d+\.\s+/.test(line)
}

function isBlockquote(line: string): boolean {
  return /^\s*>\s?/.test(line)
}

function isBlockStart(lines: string[], index: number): boolean {
  const line = lines[index]
  return (
    /^```/.test(line.trim()) ||
    isHeading(line) ||
    isBlockquote(line) ||
    isUnorderedItem(line) ||
    isOrderedItem(line) ||
    isTableHeader(lines, index)
  )
}

function renderCitationOrText(
  raw: string,
  referenceIndices: ReadonlyMap<string, number>,
  onSelectCitation: (index: number) => void,
  keyPrefix: string,
): ReactNode {
  const ids = raw.split(',').map(id => id.trim()).filter(Boolean)
  if (!ids.length || ids.some(id => !referenceIndices.has(id))) return `[${raw}]`
  return (
    <Fragment key={keyPrefix}>
      {ids.map((id, index) => {
        const refIndex = referenceIndices.get(id)!
        return (
          <button
            key={`${keyPrefix}-${index}`}
            type="button"
            className="inline-citation"
            aria-label={`查看引用 ${refIndex + 1}`}
            onClick={() => onSelectCitation(refIndex)}
          >
            [{refIndex + 1}]
          </button>
        )
      })}
    </Fragment>
  )
}

function renderInline(
  text: string,
  referenceIndices: ReadonlyMap<string, number>,
  onSelectCitation: (index: number) => void,
  keyPrefix: string,
): ReactNode[] {
  const nodes: ReactNode[] = []
  const tokenPattern = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\[[^\]\n]+\])/g
  let lastIndex = 0
  let match: RegExpExecArray | null
  let tokenIndex = 0

  while ((match = tokenPattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(text.slice(lastIndex, match.index))
    }
    const token = match[0]
    const tokenKey = `${keyPrefix}-${tokenIndex++}`
    if (token.startsWith('`') && token.endsWith('`')) {
      nodes.push(<code key={tokenKey} className="inline-code">{token.slice(1, -1)}</code>)
    } else if (token.startsWith('**') && token.endsWith('**')) {
      nodes.push(
        <strong key={tokenKey}>
          {renderInline(token.slice(2, -2), referenceIndices, onSelectCitation, tokenKey)}
        </strong>,
      )
    } else if (token.startsWith('[') && token.endsWith(']')) {
      nodes.push(renderCitationOrText(token.slice(1, -1), referenceIndices, onSelectCitation, tokenKey))
    }
    lastIndex = match.index + token.length
  }

  if (lastIndex < text.length) {
    nodes.push(text.slice(lastIndex))
  }
  return nodes
}

/** Render assistant answers as XSS-safe structured Markdown with GFM tables and citation badges. */
export function MarkdownText({ text, referenceIndices, onSelectCitation }: MarkdownTextProps) {
  const lines = text.replace(/\r\n?/g, '\n').split('\n')
  const blocks: ReactNode[] = []
  let i = 0

  while (i < lines.length) {
    const line = lines[i]
    if (!line.trim()) {
      i += 1
      continue
    }

    if (/^```/.test(line.trim())) {
      const codeLines: string[] = []
      i += 1
      while (i < lines.length && !/^```/.test(lines[i].trim())) {
        codeLines.push(lines[i])
        i += 1
      }
      if (i < lines.length) i += 1
      blocks.push(
        <pre key={`code-${blocks.length}`} className="answer-code">
          <code>{codeLines.join('\n')}</code>
        </pre>,
      )
      continue
    }

    if (isHeading(line)) {
      const match = line.match(/^(#{1,4})\s+(.*)$/)
      const level = match?.[1].length ?? 3
      const headingText = match?.[2] ?? line
      const content = renderInline(headingText, referenceIndices, onSelectCitation, `h-${blocks.length}`)
      blocks.push(
        level <= 2
          ? <h3 key={`h-${blocks.length}`} className="answer-heading">{content}</h3>
          : <h4 key={`h-${blocks.length}`} className="answer-subheading">{content}</h4>,
      )
      i += 1
      continue
    }

    if (isTableHeader(lines, i)) {
      const { cells: headers } = splitTableRow(lines[i])
      i += 2
      const rows: string[][] = []
      const trailingCitations: string[] = []
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
        const parsed = splitTableRow(lines[i])
        rows.push(parsed.cells)
        if (parsed.trailing) trailingCitations.push(parsed.trailing)
        i += 1
      }
      const blockKey = `tbl-${blocks.length}`
      blocks.push(
        <Fragment key={blockKey}>
          <div className="answer-table-wrap">
            <table className="answer-table">
              <thead>
                <tr>
                  {headers.map((cell, cellIndex) => (
                    <th key={`${blockKey}-th-${cellIndex}`}>
                      {renderInline(cell, referenceIndices, onSelectCitation, `${blockKey}-th-${cellIndex}`)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map((row, rowIndex) => (
                  <tr key={`${blockKey}-tr-${rowIndex}`}>
                    {headers.map((_, cellIndex) => (
                      <td key={`${blockKey}-td-${rowIndex}-${cellIndex}`}>
                        {renderInline(row[cellIndex] ?? '', referenceIndices, onSelectCitation, `${blockKey}-td-${rowIndex}-${cellIndex}`)}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {trailingCitations.length > 0 && (
            <p className="table-citations">
              {renderInline(trailingCitations.join(' '), referenceIndices, onSelectCitation, `${blockKey}-cit`)}
            </p>
          )}
        </Fragment>,
      )
      continue
    }

    if (isBlockquote(line)) {
      const quoteLines: string[] = []
      while (i < lines.length && isBlockquote(lines[i])) {
        quoteLines.push(lines[i].replace(/^\s*>\s?/, ''))
        i += 1
      }
      blocks.push(
        <blockquote key={`bq-${blocks.length}`} className="answer-quote">
          {quoteLines.map((quoteLine, idx) => (
            <Fragment key={`bq-${blocks.length}-${idx}`}>
              {idx > 0 && <br />}
              {renderInline(quoteLine, referenceIndices, onSelectCitation, `bq-${blocks.length}-${idx}`)}
            </Fragment>
          ))}
        </blockquote>,
      )
      continue
    }

    if (isUnorderedItem(line)) {
      const items: string[] = []
      while (i < lines.length && isUnorderedItem(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*]\s+/, ''))
        i += 1
      }
      const blockKey = `ul-${blocks.length}`
      blocks.push(
        <ul key={blockKey} className="answer-list">
          {items.map((item, idx) => (
            <li key={`${blockKey}-${idx}`}>
              {renderInline(item, referenceIndices, onSelectCitation, `${blockKey}-${idx}`)}
            </li>
          ))}
        </ul>,
      )
      continue
    }

    if (isOrderedItem(line)) {
      const items: string[] = []
      while (i < lines.length && isOrderedItem(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+\.\s+/, ''))
        i += 1
      }
      const blockKey = `ol-${blocks.length}`
      blocks.push(
        <ol key={blockKey} className="answer-list">
          {items.map((item, idx) => (
            <li key={`${blockKey}-${idx}`}>
              {renderInline(item, referenceIndices, onSelectCitation, `${blockKey}-${idx}`)}
            </li>
          ))}
        </ol>,
      )
      continue
    }

    const paragraphLines: string[] = []
    while (i < lines.length && lines[i].trim() && !isBlockStart(lines, i)) {
      paragraphLines.push(lines[i])
      i += 1
    }
    const blockKey = `p-${blocks.length}`
    blocks.push(
      <p key={blockKey}>
        {paragraphLines.map((pLine, idx) => (
          <Fragment key={`${blockKey}-${idx}`}>
            {idx > 0 && <br />}
            {renderInline(pLine, referenceIndices, onSelectCitation, `${blockKey}-${idx}`)}
          </Fragment>
        ))}
      </p>,
    )
  }

  return <div className="answer-text answer-markdown">{blocks}</div>
}
