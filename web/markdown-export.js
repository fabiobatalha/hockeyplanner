import { renderMarkdown } from './markdown.js'

const bodySize = 18
const headingSizes = [28, 25, 22, 20, 19, 18]
const blockTags = new Set(['P', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'UL', 'OL', 'PRE', 'BLOCKQUOTE', 'TABLE', 'HR'])

function canvasFont({ bold, italic, size, code }) {
  return (italic ? 'italic ' : '') + (bold ? 'bold ' : '')
    + size + 'px ' + (code ? 'monospace' : 'system-ui')
}

function* inlineChunks(nodes, style) {
  for (const node of nodes) {
    if (node.nodeType === Node.TEXT_NODE) {
      yield { text: node.textContent, style }
      continue
    }
    if (node.nodeName === 'BR') {
      yield { breakLine: true }
      continue
    }
    const next = { ...style }
    switch (node.nodeName) {
      case 'STRONG': next.bold = true; break
      case 'EM': next.italic = true; break
      case 'CODE': next.code = true; break
      case 'A': next.link = true; break
      case 'S': next.strike = true; break
    }
    yield* inlineChunks(node.childNodes, next)
  }
}

function wrapRuns(ctx, chunks, maxWidth, lineHeight, preserveSpace = false) {
  const rows = []
  let spans = []
  let position = 0
  let space = null

  function endLine() {
    rows.push({ spans, height: lineHeight })
    spans = []
    position = 0
    space = null
  }

  function add(text, style) {
    const font = canvasFont(style)
    ctx.font = font
    const width = ctx.measureText(text).width
    spans.push({ text, style, font, width, x: position })
    position += width
  }

  for (const chunk of chunks) {
    if (chunk.breakLine) {
      endLine()
      continue
    }
    const { text, style } = chunk
    const words = preserveSpace ? [...text] : text.match(/\s+|\S+/gu) ?? []
    for (const word of words) {
      if (!preserveSpace && /^\s/u.test(word)) {
        space = style
        continue
      }
      let spacing = 0
      if (space && position) {
        ctx.font = canvasFont(space)
        spacing = ctx.measureText(' ').width
      }
      ctx.font = canvasFont(style)
      const size = ctx.measureText(word).width
      if (position && position + spacing + size > maxWidth) endLine()
      if (space && position) add(' ', space)
      space = null
      if (size <= maxWidth) {
        add(word, style)
      } else {
        for (const character of word) {
          ctx.font = canvasFont(style)
          if (position && position + ctx.measureText(character).width > maxWidth) endLine()
          add(character, style)
        }
      }
    }
  }
  if (spans.length || !rows.length) endLine()
  return rows
}

export function layoutMarkdown(ctx, source, width) {
  const description = document.createDocumentFragment()
  renderMarkdown(source, description)
  const rows = []
  const body = { size: bodySize }

  function addRows(lines, x, quotes, gap = 0) {
    for (const line of lines) rows.push({ ...line, x, quotes })
    rows.at(-1).height += gap
  }

  function inline(nodes, x, quotes, style = body, gap = 8) {
    const lines = wrapRuns(ctx, inlineChunks(nodes, style), width - x, style.size + 7)
    if (lines.some(line => line.spans.length)) addRows(lines, x, quotes, gap)
  }

  function table(element, x, quotes) {
    const sourceRows = Array.from(element.rows)
    const columns = Math.max(1, ...sourceRows.map(row => row.cells.length))
    const columnWidth = (width - x) / columns
    for (const sourceRow of sourceRows) {
      const cells = Array.from(sourceRow.cells, (cell, index) => {
        const style = { ...body, bold: cell.nodeName === 'TH' }
        return wrapRuns(ctx, inlineChunks(cell.childNodes, style), columnWidth - 16, 25)
          .map(line => line.spans.map(span => ({ ...span, x: span.x + 8 + index * columnWidth })))
      })
      const count = Math.max(1, ...cells.map(cell => cell.length))
      for (let index = 0; index < count; index++) {
        rows.push({
          spans: cells.flatMap(cell => cell[index] ?? []), height: 27, x, quotes,
          table: { columns, columnWidth, last: index === count - 1 },
        })
      }
    }
  }

  function blocks(container, x = 0, quotes = []) {
    let pending = []
    function flush() {
      if (pending.length) inline(pending, x, quotes)
      pending = []
    }

    for (const node of container.childNodes) {
      const tag = node.nodeName
      if (!blockTags.has(tag)) {
        pending.push(node)
        continue
      }
      flush()
      if (tag === 'UL' || tag === 'OL') {
        for (const [index, item] of Array.from(node.children).entries()) {
          const start = rows.length
          blocks(item, x + 28, quotes)
          if (rows.length > start) {
            rows[start].marker = { x, text: tag === 'OL' ? (node.start + index) + '.' : '•' }
          }
        }
      } else if (tag === 'BLOCKQUOTE') {
        blocks(node, x + 20, [...quotes, x + 2])
      } else if (tag === 'PRE') {
        const chunks = node.textContent.replace(/\n$/, '').split('\n').flatMap((text, index) => [
          ...(index ? [{ breakLine: true }] : []), { text, style: { size: 16, code: true } },
        ])
        addRows(wrapRuns(ctx, chunks, width - x - 12, 24, true), x + 6, quotes, 8)
      } else if (tag === 'TABLE') {
        table(node, x, quotes)
      } else if (tag === 'HR') {
        rows.push({ spans: [], height: 16, x, quotes, rule: true })
      } else if (tag.startsWith('H')) {
        inline(node.childNodes, x, quotes, { size: headingSizes[Number(tag[1]) - 1], bold: true })
      } else {
        inline(node.childNodes, x, quotes)
      }
    }
    flush()
  }

  blocks(description)
  return rows
}

export function drawMarkdownRows(ctx, rows, left, y, width) {
  ctx.save()
  for (const row of rows) {
    const x = left + row.x
    ctx.fillStyle = '#c7d5ea'
    for (const quote of row.quotes) ctx.fillRect(left + quote, y, 2, row.height)
    if (row.rule) ctx.fillRect(x, y + 8, width - row.x, 1)
    if (row.table) {
      const { columns, columnWidth, last } = row.table
      for (let index = 0; index <= columns; index++) {
        ctx.fillRect(x + index * columnWidth, y, 1, row.height)
      }
      if (last) ctx.fillRect(x, y + row.height - 1, columns * columnWidth, 1)
    }
    if (row.marker) {
      ctx.font = canvasFont({ size: bodySize })
      ctx.fillStyle = '#152741'
      ctx.fillText(row.marker.text, left + row.marker.x, y)
    }
    for (const { text, style, font, width: spanWidth, x: offset } of row.spans) {
      const runX = x + offset
      if (style.code) {
        ctx.fillStyle = '#edf2f8'
        ctx.fillRect(runX, y, spanWidth, style.size + 4)
      }
      ctx.font = font
      ctx.fillStyle = style.link ? '#17449c' : '#152741'
      ctx.fillText(text, runX, y)
      if (style.link) ctx.fillRect(runX, y + style.size + 1, spanWidth, 1)
      if (style.strike) ctx.fillRect(runX, y + style.size / 2, spanWidth, 1)
    }
    y += row.height
  }
  ctx.restore()
}
