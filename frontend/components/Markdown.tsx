import type { ReactNode } from "react";

/**
 * A small Markdown renderer for the subset the Terms document actually uses.
 *
 * ⚠️ IT RETURNS REACT NODES, NEVER AN HTML STRING, AND THAT IS THE WHOLE REASON
 * IT IS HAND-WRITTEN. The obvious alternatives were a library plus a sanitiser,
 * or `dangerouslySetInnerHTML` with a regex. The second is an XSS hole waiting
 * for the day this component is pointed at something a user wrote; the first is
 * two dependencies and a sanitiser configuration to get wrong, for one document.
 * Building React elements means there is no HTML string in the pipeline at all,
 * so there is nothing for markup to escape from.
 *
 * ⚠️ IT IS DELIBERATELY NOT A FULL MARKDOWN IMPLEMENTATION. It handles headings,
 * paragraphs, bullet and numbered lists, bold, italic, inline code, links, and
 * rules — which is exactly what `docs/terms/v1.md` contains. Anything else
 * renders as plain text rather than silently disappearing, so an unsupported
 * construct in a contract is visible rather than invisible. If the document
 * grows a table, this needs to grow with it; a clause nobody can read is worse
 * than an ugly one.
 */
export default function Markdown({ source }: { source: string }) {
  return <div className="space-y-4">{blocks(source)}</div>;
}

function blocks(source: string): ReactNode[] {
  const out: ReactNode[] = [];
  const lines = source.replace(/\r\n/g, "\n").split("\n");
  let i = 0;
  let key = 0;

  while (i < lines.length) {
    const line = lines[i];

    if (!line.trim()) {
      i += 1;
      continue;
    }

    if (line.trim() === "---") {
      out.push(
        <hr key={key++} className="border-black/10 dark:border-white/10" />,
      );
      i += 1;
      continue;
    }

    const heading = /^(#{1,4})\s+(.*)$/.exec(line);
    if (heading) {
      const level = heading[1].length;
      const text = inline(heading[2]);
      const sizes = [
        "text-2xl font-semibold tracking-tight",
        "text-xl font-semibold tracking-tight mt-8",
        "text-base font-semibold mt-6",
        "text-sm font-semibold mt-4",
      ];
      const Tag = (["h1", "h2", "h3", "h4"] as const)[level - 1];
      out.push(
        <Tag key={key++} className={sizes[level - 1]}>
          {text}
        </Tag>,
      );
      i += 1;
      continue;
    }

    // Lists: consecutive lines starting with a bullet or "n." marker.
    const bullet = /^\s*[-*]\s+(.*)$/;
    const numbered = /^\s*\d+\.\s+(.*)$/;
    if (bullet.test(line) || numbered.test(line)) {
      const ordered = numbered.test(line);
      const pattern = ordered ? numbered : bullet;
      const items: ReactNode[] = [];
      while (i < lines.length && pattern.test(lines[i])) {
        let text = pattern.exec(lines[i])![1];
        i += 1;
        // A wrapped list item continues on the next indented, unmarked line.
        while (
          i < lines.length &&
          lines[i].trim() &&
          !bullet.test(lines[i]) &&
          !numbered.test(lines[i]) &&
          !/^#{1,4}\s/.test(lines[i]) &&
          lines[i].startsWith("  ")
        ) {
          text += " " + lines[i].trim();
          i += 1;
        }
        items.push(<li key={items.length}>{inline(text)}</li>);
      }
      out.push(
        ordered ? (
          <ol key={key++} className="ml-5 list-decimal space-y-1.5 text-sm">
            {items}
          </ol>
        ) : (
          <ul key={key++} className="ml-5 list-disc space-y-1.5 text-sm">
            {items}
          </ul>
        ),
      );
      continue;
    }

    // A paragraph runs to the next blank line.
    const paragraph: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      lines[i].trim() !== "---" &&
      !/^#{1,4}\s/.test(lines[i]) &&
      !bullet.test(lines[i]) &&
      !numbered.test(lines[i])
    ) {
      paragraph.push(lines[i].trim());
      i += 1;
    }
    out.push(
      <p key={key++} className="text-sm leading-relaxed">
        {inline(paragraph.join(" "))}
      </p>,
    );
  }

  return out;
}

/**
 * Bold, italic, inline code and links, in one pass.
 *
 * One regex with alternatives rather than four sequential passes: running them
 * in sequence means an earlier pass has already replaced text a later one is
 * scanning, and the bugs from that are the classic ones — bold inside a link
 * URL, emphasis markers eaten out of code spans.
 */
function inline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  const pattern =
    /(\*\*([^*]+)\*\*)|(\*([^*]+)\*)|(`([^`]+)`)|(\[([^\]]+)\]\(([^)]+)\))/g;
  let last = 0;
  let match: RegExpExecArray | null;
  let key = 0;

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > last) out.push(text.slice(last, match.index));

    if (match[2] !== undefined) {
      out.push(<strong key={key++}>{match[2]}</strong>);
    } else if (match[4] !== undefined) {
      out.push(<em key={key++}>{match[4]}</em>);
    } else if (match[6] !== undefined) {
      out.push(
        <code
          key={key++}
          className="rounded bg-black/5 px-1 py-0.5 font-mono text-xs dark:bg-white/10"
        >
          {match[6]}
        </code>,
      );
    } else if (match[8] !== undefined) {
      const href = match[9];
      // ⚠️ ONLY http(s) AND mailto. `javascript:` in an href is script
      // execution, and this component is one edit away from rendering text
      // somebody else wrote. Anything else renders as plain text.
      const safe = /^(https?:|mailto:)/i.test(href);
      out.push(
        safe ? (
          <a key={key++} href={href} className="underline underline-offset-2">
            {match[8]}
          </a>
        ) : (
          <span key={key++}>{match[8]}</span>
        ),
      );
    }
    last = pattern.lastIndex;
  }

  if (last < text.length) out.push(text.slice(last));
  return out;
}
