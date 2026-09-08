import JsonLd from "@/components/seo/JsonLd";
import MarketShell from "@/components/dine/market/MarketShell";
import {
  breadcrumbs,
  faqPage,
  graph,
  organization,
  service,
  webPage,
  website,
  type Faq,
} from "@/lib/seo/schema";

/**
 * `/dine` — the marketplace, and now a SERVER component wrapping one client
 * island.
 *
 * ⚠️ WHY THIS FILE STOPPED BEING `"use client"`. Measured on production: this
 * page shipped **64 indexable words**, and every one of them was the
 * geolocation permission prompt. A crawler grants no permission, so it never
 * got past `LocationGate` to the rails — no kitchen, no cuisine, no locality,
 * no price reached any index. `/` shipped 701 words by comparison.
 *
 * ⚠️ THE GATE IS UNCHANGED AND STILL WALLS THE RAILS. That was the explicit
 * call: no UX change. What is added is page copy BELOW it, in the server
 * response, that every visitor and every crawler receives identically —
 * scroll past the gate and it is there. Serving text to a bot that a person
 * cannot reach is cloaking, and it is worth being precise that this is not
 * that.
 *
 * ⚠️ SO THE CEILING HERE IS DELIBERATE. This page can now win its brand and
 * category terms. It cannot win "biryani in Banjara Hills", because no dish
 * or kitchen name is in the HTML for anything to match — that needs either
 * the market rendered on the server or per-kitchen pages at `/dine/<slug>`,
 * and neither is in scope.
 */

const TITLE = "Order food on WhatsApp in Hyderabad — NOKVO Dine";
const DESCRIPTION =
  "Find kitchens near you in Hyderabad and order on WhatsApp — no app to install. Delivery quoted before you pay, and a tracking link that knows where your rider is.";

/**
 * ⚠️ RENDERED AND MARKED UP FROM THIS ONE ARRAY. Same rule as the landing
 * page: `FAQPage` schema describing text a visitor cannot see draws a manual
 * action, so there is exactly one copy of these words.
 *
 * Grounded, not pitched. The 3 km radius is the launch default quoted by
 * `LocationGate`; "never stored" is that component's own promise; the courier
 * list and the tracker's four states are the `NIGHT` beats on `/`; the
 * languages are the system prompt in `backend/app/chat/api.py`.
 */
const FAQ: readonly Faq[] = [
  {
    q: "Do I need to install an app to order?",
    a: "No. NOKVO Dine hands you off to the kitchen's own WhatsApp, so you order in the app you already have open. There is nothing to download and no account to make.",
  },
  {
    q: "How does ordering on NOKVO Dine work?",
    a: "Browse the kitchens near you, pick one, and the conversation opens in WhatsApp. The kitchen's assistant knows its menu, takes the order in your own words, and quotes delivery before you pay.",
  },
  {
    q: "How far away are the kitchens you show me?",
    a: "Recommendations are kept within about 3 km of where you are, so a pick is something that can actually reach you hot. You can also browse every kitchen in the city instead, and those bands are labelled as browsing rather than as recommendations.",
  },
  {
    q: "Do you store my location?",
    a: "No. Your location is used to work out distances and is never stored. You can also decline it entirely and browse the whole city.",
  },
  {
    q: "Who delivers my order?",
    a: "Pidge, Uber Direct, or the restaurant's own rider — whichever is cheapest and can actually reach you. The delivery fee is quoted at checkout, before you pay, so it is never a surprise.",
  },
  {
    q: "Can I track my order?",
    a: "Yes. You get a tracking link that knows which of four states your rider is in, and it updates as they move.",
  },
  {
    q: "Can I order in Telugu or Hindi?",
    a: "Yes. The assistant replies in the language and script you wrote in — Telugu script, Devanagari, or romanised Hinglish.",
  },
  {
    q: "Which city is NOKVO Dine available in?",
    a: "Hyderabad. NOKVO Dine is built and run by NOKVO AI LLP in Hyderabad, Telangana.",
  },
];

const STEPS = [
  {
    title: "Find a kitchen",
    body: "Kitchens near you, ranked on what people actually reorder from them rather than on what anyone paid to be seen. Open hours are on every card, so you are never messaging a shuttered kitchen.",
  },
  {
    title: "Order in WhatsApp",
    body: "The kitchen's assistant reads “not too spicy” and answers from its own menu — variants, add-ons, the questions a dish needs to ask. It quotes prices from the card and never invents one, and it hands you to a human the moment you ask for one.",
  },
  {
    title: "Watch it come to you",
    body: "Delivery is quoted before you pay. Once the kitchen accepts, you get a tracking link that follows the rider through to the door, and an invoice for the order.",
  },
];

export default function DinePage() {
  return (
    <>
      <JsonLd
        schema={graph([
          organization(),
          website(),
          webPage({ path: "/dine", name: TITLE, description: DESCRIPTION }),
          service({
            name: "Food ordering on WhatsApp",
            description:
              "Discover restaurants near you in Hyderabad and order from them on WhatsApp, with delivery quoted before payment and live order tracking.",
            audience: "Diners",
          }),
          breadcrumbs([
            { name: "NOKVO Dine", path: "/" },
            { name: "Order food", path: "/dine" },
          ]),
          faqPage(FAQ),
        ])}
      />

      <MarketShell>
        {/* Below the gate and below the rails: the same words for everyone. */}
        <section className="mx-auto w-full max-w-[80rem] px-4 pt-4 pb-2 sm:px-6">
          <div className="border-t border-dine-line pt-10">
            <h2 className="dine-display max-w-[20ch] text-[28px] leading-[1.12] text-dine-ink sm:text-[34px]">
              Order food on WhatsApp in Hyderabad.
            </h2>
            <p className="mt-4 max-w-[62ch] text-[15px] leading-relaxed text-dine-ink-2">
              NOKVO Dine is where you find a kitchen near you and order from it
              without installing anything. Every restaurant here answers on its
              own WhatsApp number, with an assistant that knows its menu, its
              hours and its prices — and hands you to the owner the moment you
              ask for a person.
            </p>
          </div>

          <div className="mt-12">
            <h2 className="text-[13px] font-medium tracking-[0.18em] text-dine-ink-3 uppercase">
              How ordering works
            </h2>
            <ol className="mt-5 grid grid-cols-1 gap-x-8 sm:grid-cols-3">
              {STEPS.map((step, index) => (
                <li key={step.title} className="border-t border-dine-line py-6">
                  <span className="text-[12px] font-medium text-dine-ink-3">
                    {String(index + 1).padStart(2, "0")}
                  </span>
                  <h3 className="mt-2 text-[16px] font-medium text-dine-ink">
                    {step.title}
                  </h3>
                  <p className="mt-2 text-[14px] leading-relaxed text-dine-ink-2">
                    {step.body}
                  </p>
                </li>
              ))}
            </ol>
          </div>

          <div className="mt-12">
            <h2 className="text-[13px] font-medium tracking-[0.18em] text-dine-ink-3 uppercase">
              Questions
            </h2>
            {/* `dt`/`dd`, with the question as an `h3` so the outline survives
                — the questions are the part a search result shows. */}
            <dl className="mt-5 grid grid-cols-1 gap-x-10 sm:grid-cols-2">
              {FAQ.map((item) => (
                <div key={item.q} className="border-t border-dine-line py-6">
                  <dt>
                    <h3 className="text-[15.5px] font-medium text-dine-ink">
                      {item.q}
                    </h3>
                  </dt>
                  <dd className="mt-2 max-w-[52ch] text-[14px] leading-relaxed text-dine-ink-2">
                    {item.a}
                  </dd>
                </div>
              ))}
            </dl>
          </div>

          <p className="mt-12 border-t border-dine-line pt-6 text-[13px] leading-relaxed text-dine-ink-3">
            NOKVO Dine · a product of NOKVO AI LLP, Hyderabad, Telangana ·{" "}
            <a className="dine-focus underline underline-offset-4" href="mailto:support@nokvo.org">
              support@nokvo.org
            </a>
          </p>
        </section>
      </MarketShell>
    </>
  );
}
