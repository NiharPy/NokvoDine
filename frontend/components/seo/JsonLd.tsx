/**
 * Emits one `<script type="application/ld+json">`.
 *
 * A server component with no `"use client"`, so the structured data is in the
 * HTML of the first response. That is not a nicety: a crawler that does not
 * execute JavaScript — which includes several of the answer-engine fetchers
 * named in `app/robots.ts` — only ever sees what the server sent.
 *
 * ⚠️ `<` IS ESCAPED, AND IT IS NOT OPTIONAL. Any string that reaches this from
 * page copy could contain `</script>`, which would close this tag early and
 * spill the rest of the JSON into the document as markup — an XSS sink in the
 * general case and a silently broken schema in the harmless one. `<` is
 * valid JSON, parses back to `<`, and cannot terminate a tag.
 *
 * `dangerouslySetInnerHTML` is the only way to write a script body in React;
 * children would be escaped into HTML entities that `JSON.parse` then rejects.
 */
export default function JsonLd({ schema }: { schema: object | object[] }) {
  return (
    <script
      type="application/ld+json"
      dangerouslySetInnerHTML={{
        __html: JSON.stringify(schema).replace(/</g, "\\u003c"),
      }}
    />
  );
}
