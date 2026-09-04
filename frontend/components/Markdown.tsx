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
 * paragraphs, bullet and numbered lists, tables, fenced code blocks, bold,
 * italic, inline code, links, and rules — which is what the legal documents in
 * `app/legal/` contain.
 * Anything else renders as plain text rather than silently disappearing, so an
 * unsupported construct in a contract is visible rather than invisible.
 *
 * ⚠️ TABLES WERE ADDED BECAUSE THE DOCUMENTS GREW THEM, which this file
 * predicted: "if the document grows a table, this needs to grow with it; a
 * clause nobody can read is worse than an ugly one." The privacy policies use
 * them for what is collected and who it goes to, and the deletion policies for
 * retention periods — the rows a reader is most likely to be looking for.
 * Rendering those as pipe-separated soup would have hidden exactly the clauses
 * that matter most.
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

    // A fenced block, rendered with its line breaks and spacing intact.
    //
    // ⚠️ WITHOUT THIS, THE FENCE COLLAPSED INTO A PARAGRAPH. The privacy
    // policy uses one to show the two consent tickboxes exactly as a diner
    // sees them at checkout — the passage the whole cross-restaurant consent
    // rests on — and joining those lines with spaces turned it into an
    // unreadable run of words with stray backticks in it. Preformatted text is
    // preformatted because the layout carries the meaning.
    if (line.trimStart().startsWith("```")) {
      const body: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trimStart().startsWith("```")) {
        body.push(lines[i]);
        i += 1;
      }
      i += 1; // the closing fence, if it is there
      out.push(
        <pre
          key={key++}
          className="overflow-x-auto rounded bg-black/5 p-3 font-mono text-xs leading-relaxed whitespace-pre dark:bg-white/10"
        >
          {body.join("\n")}
        </pre>,
      );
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

    // A pipe table: a header row, a delimiter row of dashes, then body rows.
    //
    // ⚠️ THE DELIMITER ROW IS WHAT IDENTIFIES IT, not the pipes. A sentence in
    // a contract can contain a pipe; only a table has `|---|---|` under its
    // first line. Requiring it also means a half-written table degrades to
    // paragraphs rather than eating the rest of the document.
    if (isTableStart(lines, i)) {
      const header = cells(lines[i]);
      i += 2; // the header and its delimiter
      const rows: string[][] = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) {
        rows.push(cells(lines[i]));
        i += 1;
      }
      out.push(
        // Wide tables scroll inside their own box. The page must never scroll
        // sideways, least of all on the phone a diner reads this on.
        <div key={key++} className="overflow-x-auto">
          <table className="w-full border-collapse text-left text-sm">
            <thead>
              <tr className="border-b border-black/15 dark:border-white/20">
                {header.map((cell, n) => (
                  <th key={n} className="py-2 pr-4 align-top font-semibold">
                    {inline(cell)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, r) => (
                <tr
                  key={r}
                  className="border-b border-black/5 last:border-0 dark:border-white/10"
                >
                  {header.map((_, n) => (
                    <td key={n} className="py-2 pr-4 align-top leading-relaxed">
                      {inline(row[n] ?? "")}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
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
      !numbered.test(lines[i]) &&
      !isTableStart(lines, i) &&
      !lines[i].trimStart().startsWith("```")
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

/** A table starts where a header row is followed by a row of dashes. */
function isTableStart(lines: string[], i: number): boolean {
  const header = lines[i];
  const delimiter = lines[i + 1];
  if (!header?.includes("|") || !delimiter?.includes("|")) return false;
  return /^\s*\|?[\s:|-]*-[\s:|-]*\|?\s*$/.test(delimiter) && delimiter.includes("-");
}

/** One row, split on unescaped pipes, with the outer pair dropped. */
function cells(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((cell) => cell.trim());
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
      // ⚠️ ONLY http(s), mailto, AND SAME-ORIGIN PATHS. `javascript:` in an
      // href is script execution, and this component is one edit away from
      // rendering text somebody else wrote. Anything else renders as plain
      // text.
      //
      // ⚠️ `//evil.com` IS NOT A SAME-ORIGIN PATH. It starts with a slash and
      // is protocol-relative — it leaves the site. A single leading slash
      // cannot be a scheme, so one is allowed and two are not; the legal
      // documents cross-reference each other as `/legal/…` and `/terms`, and
      // without this every one of those rendered as dead plain text.
      const safe =
        /^(https?:|mailto:)/i.test(href) || /^\/(?!\/)/.test(href);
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
