import { Fragment, type ReactNode } from "react";

/**
 * Renders the markdown the models actually emit.
 *
 * `app/chat/composer.py` STRIPS markdown, correctly — WhatsApp uses `*single*`
 * for bold and renders `**double**` as literal asterisks, so leaving it in
 * produces visible junk in a diner's chat. The web has no such limitation, so
 * here the right move is the opposite one: render it.
 *
 * Still deliberately not a markdown library. A full parser would mean a
 * dependency, a sanitiser, and `dangerouslySetInnerHTML` on model output —
 * three new ways to be wrong about text a stranger's phone will display. This
 * builds React nodes directly, so nothing is ever interpreted as HTML and no
 * amount of angle brackets in an answer can produce an element.
 *
 * WHAT IT COVERS, and why that list and not more: headings, ordered and
 * unordered lists (one level of nesting), block quotes, rules, bold, italic,
 * inline code and links. That is what live answers from `POST /api/chat`
 * contain — checked against real streams, not guessed. Tables and fenced code
 * blocks are not in it because a food-recommendation model does not emit them;
 * a stray fence degrades to literal backticks rather than to broken layout.
 *
 * The one thing here that is not markdown: rupee amounts are wrapped in
 * `.dine-price`, which gives them tabular figures. Prices are what a diner
 * scans an answer for, and proportional digits visibly jitter as the answer
 * streams in.
 */
export function RichText({ text }: { text: string }) {
  return <>{renderBlocks(parseBlocks(text.split("\n")))}</>;
}

// ---------------------------------------------------------------- block level

type Block =
  | { kind: "p"; lines: string[] }
  | { kind: "h"; level: 1 | 2 | 3; text: string }
  | { kind: "quote"; lines: string[] }
  | { kind: "hr" }
  | { kind: "list"; ordered: boolean; items: string[][] };

const HEADING = /^(#{1,3})\s+(.*)$/;
const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/;
const QUOTE = /^\s*>\s?(.*)$/;
/** `- x`, `* x`, `• x`, `1. x`, `1) x` — capturing the indent that precedes it. */
const MARKER = /^(\s*)(?:([-*•])|(\d{1,2})[.)])\s+(.*)$/;

function indentOf(line: string): number {
  return line.length - line.trimStart().length;
}

function parseBlocks(lines: string[]): Block[] {
  const blocks: Block[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    if (!line.trim()) {
      i++;
      continue;
    }

    if (RULE.test(line)) {
      blocks.push({ kind: "hr" });
      i++;
      continue;
    }

    const heading = HEADING.exec(line.trim());
    if (heading) {
      blocks.push({
        kind: "h",
        level: heading[1].length as 1 | 2 | 3,
        text: heading[2],
      });
      i++;
      continue;
    }

    if (QUOTE.test(line)) {
      const quoted: string[] = [];
      while (i < lines.length) {
        const match = QUOTE.exec(lines[i]);
        if (!match) break;
        quoted.push(match[1]);
        i++;
      }
      blocks.push({ kind: "quote", lines: quoted });
      continue;
    }

    const marker = MARKER.exec(line);
    if (marker) {
      const [list, next] = takeList(lines, i);
      blocks.push(list);
      i = next;
      continue;
    }

    // Anything else is a paragraph, running until a blank line or the start of
    // some other block. Soft line breaks inside it are preserved — the models
    // use them to separate questions they are asking the diner, and collapsing
    // those into one wall of text is exactly the wrong reading of the intent.
    const paragraph: string[] = [];
    while (i < lines.length) {
      const current = lines[i];
      if (
        !current.trim() ||
        RULE.test(current) ||
        HEADING.test(current.trim()) ||
        QUOTE.test(current) ||
        MARKER.test(current)
      ) {
        break;
      }
      paragraph.push(current.trim());
      i++;
    }
    blocks.push({ kind: "p", lines: paragraph });
  }

  return blocks;
}

/**
 * Consume one list starting at `start`, returning it and the index after it.
 *
 * An item owns every following line indented past the list's own indent — that
 * is how a nested bullet ends up inside its parent rather than as a sibling.
 * Those lines are handed back to `parseBlocks` de-dented, so nesting costs no
 * extra parser: a sub-list is just a list parsed one level in.
 */
function takeList(lines: string[], start: number): [Block, number] {
  const first = MARKER.exec(lines[start])!;
  const indent = first[1].length;
  const ordered = first[3] !== undefined;
  const items: string[][] = [];
  let i = start;

  while (i < lines.length) {
    const line = lines[i];

    if (!line.trim()) {
      // A blank line ends the list unless the list visibly continues after it.
      const next = lines.slice(i + 1).find((l) => l.trim());
      const continues =
        next !== undefined &&
        (indentOf(next) > indent ||
          (MARKER.exec(next)?.[1].length === indent &&
            (MARKER.exec(next)![3] !== undefined) === ordered));
      if (!continues) break;
      i++;
      continue;
    }

    const match = MARKER.exec(line);
    const sameLevel = match && match[1].length === indent;
    // A marker of the other kind at this indent starts a different list.
    if (sameLevel && (match[3] !== undefined) !== ordered) break;
    if (!sameLevel && indentOf(line) <= indent) break;

    if (sameLevel) {
      items.push([match[4]]);
      i++;
      continue;
    }

    // A continuation or nested line: strip one level of indent and keep it
    // with the item above.
    if (items.length === 0) break;
    items[items.length - 1].push(line.slice(indent + 2));
    i++;
  }

  return [{ kind: "list", ordered, items }, i];
}

function renderBlocks(blocks: Block[]): ReactNode[] {
  return blocks.map((block, index) => {
    switch (block.kind) {
      case "hr":
        return <hr key={index} />;
      case "h": {
        const Tag = (["h1", "h2", "h3"] as const)[block.level - 1];
        return <Tag key={index}>{renderInline(block.text)}</Tag>;
      }
      case "quote":
        return <blockquote key={index}>{softLines(block.lines)}</blockquote>;
      case "p":
        return <p key={index}>{softLines(block.lines)}</p>;
      case "list": {
        const List = block.ordered ? "ol" : "ul";
        return (
          <List key={index}>
            {block.items.map((item, itemIndex) => (
              <li key={itemIndex}>
                {/* The item's own text, then whatever was nested under it. */}
                {renderInline(item[0])}
                {item.length > 1 && renderBlocks(parseBlocks(item.slice(1)))}
              </li>
            ))}
          </List>
        );
      }
    }
  });
}

/** Lines within one block, separated by <br> rather than by paragraph gaps. */
function softLines(lines: string[]): ReactNode[] {
  return lines.map((line, index) => (
    <Fragment key={index}>
      {renderInline(line)}
      {index < lines.length - 1 && <br />}
    </Fragment>
  ));
}

// --------------------------------------------------------------- inline level

/**
 * One pass, alternatives tried left to right at each position — which is what
 * makes `**bold**` win over `*italic*` without a second lookahead. Code spans
 * come first so their contents are never re-read as markup.
 */
const INLINE =
  /(`[^`\n]+`)|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)|\*\*([^\n]+?)\*\*|__([^\n]+?)__|\*(?!\s)([^*\n]+?)\*|(?<![A-Za-z0-9])_(?!\s)([^_\n]+?)_(?![A-Za-z0-9])/g;

function renderInline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let key = 0;

  for (const match of text.matchAll(INLINE)) {
    const at = match.index;
    if (at > last) out.push(...withPrices(text.slice(last, at), key++));

    const [, code, linkText, href, bold, boldAlt, italic, italicAlt] = match;
    if (code !== undefined) {
      out.push(<code key={key++}>{code.slice(1, -1)}</code>);
    } else if (href !== undefined) {
      // http(s) only, enforced by the pattern — `javascript:` can never reach
      // an href from here, whatever the model writes.
      out.push(
        <a key={key++} href={href} target="_blank" rel="noopener noreferrer">
          {linkText}
        </a>,
      );
    } else if (bold !== undefined || boldAlt !== undefined) {
      out.push(<strong key={key++}>{renderInline(bold ?? boldAlt)}</strong>);
    } else {
      out.push(<em key={key++}>{renderInline(italic ?? italicAlt)}</em>);
    }

    last = at + match[0].length;
  }

  if (last < text.length) out.push(...withPrices(text.slice(last), key));
  return out;
}

/** ₹420, ₹1,250.50, Rs 300, INR 300 — anything a menu price is written as. */
const PRICE = /(?:₹|Rs\.?\s?|INR\s?)\d[\d,]*(?:\.\d{1,2})?/gi;

function withPrices(text: string, keyBase: number): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let key = 0;

  for (const match of text.matchAll(PRICE)) {
    if (match.index > last) out.push(text.slice(last, match.index));
    out.push(
      <span key={`${keyBase}-${key++}`} className="dine-price">
        {match[0]}
      </span>,
    );
    last = match.index + match[0].length;
  }

  if (last < text.length) out.push(text.slice(last));
  return out;
}
