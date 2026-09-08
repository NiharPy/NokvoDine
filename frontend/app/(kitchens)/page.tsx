import Link from "next/link";

import JoinForm from "@/components/kitchens/JoinForm";
import Reveal from "@/components/kitchens/Reveal";
import Thread from "@/components/kitchens/Thread";
import TopBar from "@/components/kitchens/TopBar";
import JsonLd from "@/components/seo/JsonLd";
import {
  faqPage,
  graph,
  organization,
  service,
  webPage,
  website,
  type Faq,
} from "@/lib/seo/schema";

/**
 * `/` — the front door, and the page that asks a restaurant to join.
 *
 * ⚠️ A SERVER COMPONENT WITH FOUR CLIENT ISLANDS, not a client page. Almost
 * everything here is static copy, and copy has no business crossing the
 * server/client boundary. Only the four things that genuinely need a browser
 * are `"use client"`: the header's scroll flag, the ambient parallax, the
 * conversation that plays itself, and the form.
 *
 * THE STRUCTURE IS FOUR MOVEMENTS AND A FORM. The rail down the left is
 * signage rather than navigation — it names the section the way a shop front
 * names itself, and it is what lets the text block sit off-centre without
 * looking as though it fell there.
 */

/** The sections, and the vertical label each one carries. */
function Rail({ label }: { label: string }) {
  return (
    <div className="flex items-center gap-3.5 self-start pt-1 max-md:flex-row md:sticky md:top-22 md:flex-col md:items-center md:gap-4">
      <span className="h-px w-8 bg-kitchen-hairline-2 md:h-14 md:w-px" />
      <span className="kitchen-vlabel text-[0.665rem] font-medium text-kitchen-ink-3 uppercase">
        {label}
      </span>
    </div>
  );
}

function Section({
  label,
  children,
  className = "",
  id,
}: {
  label: string;
  children: React.ReactNode;
  className?: string;
  id?: string;
}) {
  return (
    <section id={id} className={className}>
      <div className="mx-auto grid max-w-[1200px] grid-cols-1 items-start gap-y-6 px-[var(--kitchen-gut)] md:grid-cols-[var(--kitchen-rail)_minmax(0,1fr)]">
        <Rail label={label} />
        <div>{children}</div>
      </div>
    </section>
  );
}

/** Each beat of a night, labelled by WHO acts.
 *
 *  ⚠️ NOT NUMBERED 01/02/03. The order matters, but what actually changes from
 *  one step to the next is the hand doing the work — and naming the actor says
 *  something true that a numeral only decorates. */
const NIGHT = [
  {
    who: "The guest",
    title: "Finds you without looking for you",
    body: "Someone asks the Dine bot what's good near Banjara Hills tonight. Your kitchen comes back with the two dishes people actually reorder from it — ranked on real order history, not on what you paid.",
  },
  {
    who: "Your agent",
    title: "Takes the order in your voice",
    body: "It reads “not too spicy” and answers from your menu — variants, add-ons, the questions a dish needs to ask. It quotes prices from your card and never invents one. When a guest wants a human, it hands the thread to you and stays quiet until you're done.",
  },
  {
    who: "The kitchen",
    title: "Sees it with a clock on it",
    body: "The order lands in your console the second it's placed. You accept inside the window you set — twenty minutes by default — or it cancels itself and tells the guest. Nobody waits on a kitchen that has gone quiet, and you set a ceiling on how many orders run at once.",
  },
  {
    who: "The courier",
    title: "Is whoever is cheapest and actually there",
    body: "Pidge, Uber Direct, or your own rider on your own fee — quoted at checkout, before the guest pays, so a delivery charge is never a surprise on either side. The guest gets a tracking link that knows which of four states the rider is in.",
  },
];

const INCLUDED = [
  {
    title: "Your own WhatsApp number",
    body: "Connected through Meta directly — we are an approved Tech Provider, so the number and the conversations stay yours. Leaving takes them with you.",
  },
  {
    title: "A menu in your own words",
    body: "Type it, or paste what you already have and let it parse. Half plates, spice levels, the two questions a biryani always needs asked — all of it holds.",
  },
  {
    title: "Live orders, with a timer",
    body: "One screen. Accept, reject, mark ready. Set your hours as real clock times so nothing arrives at 3 am, and a ceiling so a rush cannot bury the pass.",
  },
  {
    title: "Delivery, already routed",
    body: "Three courier networks and your own riders behind one switch, priced per order and quoted before checkout. Turn any of them off on a bad night.",
  },
  {
    title: "A tax invoice per order",
    body: "Your GSTIN is checked against your PAN when you onboard, then an invoice is generated and sent on every order. No spreadsheet at the end of the month.",
  },
  {
    title: "What people asked you for",
    body: "Every dish a guest wanted and you did not have, ranked. It is the only honest menu research there is, and it comes out of conversations you already had.",
  },
];

/**
 * The questions an owner actually asks, and the last section before the form.
 *
 * ⚠️ THIS ARRAY IS RENDERED AND MARKED UP FROM THE SAME SOURCE. It draws the
 * visible list below AND feeds `faqPage()` in the JSON-LD. Google treats
 * `FAQPage` describing text a visitor cannot see as spam and hands out a
 * manual action for it, so the two must not be separate copies that drift —
 * hence one array, mapped twice.
 *
 * ⚠️ EVERY NUMBER HERE IS CHECKED AGAINST THE CODE, NOT THE PITCH.
 * ₹7,500/month and "monthly on the 1st, nothing upfront" are
 * `backend/app/models/plan.py`; the twenty-minute window and the courier list
 * are the beats in `NIGHT` above; the languages are the system prompt in
 * `backend/app/chat/api.py`. An answer engine will quote these verbatim to
 * somebody deciding whether to call us, so a number that flatters is a number
 * that gets us caught.
 */
const FAQ: readonly Faq[] = [
  {
    q: "Do I need a new phone number?",
    a: "No. NOKVO Dine runs on the number your regulars already have. You keep it, and the WhatsApp Business app you already use keeps working on your phone.",
  },
  {
    q: "Can I still reply to customers myself?",
    a: "Yes. Type into the same thread from your own phone and the assistant goes quiet for ten minutes so it never talks over you. It picks back up on its own once you are done.",
  },
  {
    q: "What does NOKVO Dine cost?",
    a: "A flat ₹7,500 a month, billed monthly on the 1st, with nothing paid upfront. There is no commission on orders — the monthly fee is the whole of what we charge, whatever the kitchen sells.",
  },
  {
    q: "How do orders reach my kitchen?",
    a: "They land in your console the moment they are placed, with a timer on them. Accept inside the window you set — twenty minutes by default — or the order cancels itself and tells the guest. You also set how many orders may run at once.",
  },
  {
    q: "Who delivers the food?",
    a: "Pidge, Uber Direct, or your own rider on your own fee. The cheapest courier that can actually reach you is quoted at checkout, before the guest pays, so a delivery charge is never a surprise on either side.",
  },
  {
    q: "Does it understand Telugu and Hindi?",
    a: "Yes. The assistant answers in the language and script the diner wrote in — Telugu script, Devanagari, or romanised Hinglish — rather than pushing everyone into English.",
  },
  {
    q: "How long does setup take?",
    a: "About a week. A rep comes to you, sets the number up in person, puts your menu in your own words, and stays on the first night of service.",
  },
  {
    q: "Where is NOKVO Dine available?",
    a: "Hyderabad, and we are taking kitchens now. NOKVO Dine is built and run by NOKVO AI LLP in Hyderabad, Telangana.",
  },
];

export default function KitchensPage() {
  return (
    <>
      {/* Server-rendered, so the crawlers that never run JavaScript still get
          it. One `@graph` rather than four loose blocks — see `lib/seo/schema`. */}
      <JsonLd
        schema={graph([
          organization(),
          website(),
          webPage({
            path: "/",
            name: "WhatsApp ordering for restaurants — NOKVO Dine for Kitchens",
            description:
              "Your kitchen, answering on WhatsApp. An AI that knows your menu, your hours and your voice — taking orders on your own number. Live in Hyderabad.",
          }),
          service({
            name: "WhatsApp ordering for restaurants",
            description:
              "An AI assistant that takes orders on a restaurant's own WhatsApp number, routes delivery, and hands the thread back the moment the owner replies themselves.",
            audience: "Restaurant owners",
          }),
          faqPage(FAQ),
        ])}
      />
      <TopBar />
      <Reveal />

      <main>
        {/* ------------------------------------------------------------ hero */}
        <section className="px-[var(--kitchen-gut)] pt-[clamp(8.5rem,19vh,13rem)] pb-[clamp(5.5rem,12vh,9rem)]">
          <div className="mx-auto grid max-w-[1200px] grid-cols-1 items-center gap-x-[clamp(2.5rem,6vw,5.5rem)] gap-y-14 lg:grid-cols-[1.02fr_0.86fr]">
            <div>
              <p
                data-reveal
                className="text-[0.665rem] font-medium tracking-[0.22em] text-kitchen-ink-3 uppercase"
              >
                Hyderabad · now taking kitchens
              </p>
              <h1
                data-reveal
                className="kitchen-display mt-6 text-[clamp(2.6rem,6.4vw,5.35rem)] leading-[1.1] text-kitchen-ink-soft"
              >
                Your kitchen,
                <br />
                answering on{" "}
                <span className="text-kitchen-ink">WhatsApp</span>.
              </h1>
              <p
                data-reveal
                className="mt-8 max-w-[34ch] text-[clamp(1.03rem,1.35vw,1.22rem)] leading-relaxed font-light text-kitchen-ink-2"
              >
                An AI that knows your menu, your hours and your voice — taking
                orders on your own number, all evening, without anyone in the
                shop touching a phone.
              </p>
              <div data-reveal className="mt-10 flex flex-wrap items-center gap-6">
                <a
                  href="#apply"
                  className="kitchen-focus group inline-flex items-center gap-2.5 rounded-[3px] border border-kitchen-ink bg-kitchen-ink px-6 py-3 text-[0.86rem] font-medium tracking-wide text-kitchen-paper transition-opacity duration-300 hover:opacity-80"
                >
                  Join the network
                  <span
                    className="transition-transform duration-500 ease-out group-hover:translate-x-1"
                    aria-hidden="true"
                  >
                    →
                  </span>
                </a>
                <a
                  href="#night"
                  className="kitchen-focus inline-flex items-center rounded-[3px] border border-kitchen-hairline-2 px-6 py-3 text-[0.86rem] font-medium tracking-wide text-kitchen-ink-2 transition-colors duration-300 hover:border-kitchen-ink hover:text-kitchen-ink"
                >
                  See how a night runs
                </a>
              </div>
            </div>

            <div data-reveal>
              <Thread />
            </div>
          </div>
        </section>

        {/* --------------------------------------------------- a night, end to end */}
        <Section
          id="night"
          label="A night, end to end"
          className="py-[clamp(6rem,14.5vh,10.5rem)]"
        >
          <div className="max-w-[40ch]">
            <p
              data-reveal
              className="text-[0.665rem] font-medium tracking-[0.22em] text-kitchen-ink-3 uppercase"
            >
              What actually happens
            </p>
            <h2
              data-reveal
              className="kitchen-display mt-4 text-[clamp(1.7rem,3.1vw,2.5rem)] leading-tight"
            >
              Four hands touch an order.
              <br />
              None of them are yours.
            </h2>
            <p data-reveal className="mt-5 font-light text-kitchen-ink-2">
              Every step below runs whether or not anyone is free to look at a
              screen. The kitchen&rsquo;s only job is the one it came for:
              accept, and cook.
            </p>
          </div>

          <div className="mt-[clamp(3rem,6vh,4.5rem)] flex flex-col">
            {NIGHT.map((beat, index) => (
              <div
                key={beat.who}
                data-reveal
                className={`group grid grid-cols-1 gap-x-[clamp(1.25rem,4vw,3.5rem)] gap-y-3 border-t border-kitchen-hairline py-8 transition-colors duration-500 hover:border-kitchen-hairline-2 sm:grid-cols-[minmax(0,10rem)_minmax(0,1fr)] ${
                  index === NIGHT.length - 1 ? "border-b" : ""
                }`}
              >
                <div className="flex items-baseline gap-2.5">
                  <span
                    className="size-1.5 shrink-0 rounded-full bg-kitchen-hairline-2 transition-all duration-500 group-hover:scale-135 group-hover:bg-kitchen-ink"
                    aria-hidden="true"
                  />
                  <span className="text-[0.665rem] font-medium tracking-[0.22em] text-kitchen-ink-2 uppercase">
                    {beat.who}
                  </span>
                </div>
                <div>
                  <h3 className="text-[clamp(1.06rem,1.5vw,1.24rem)] font-medium">
                    {beat.title}
                  </h3>
                  <p className="mt-2 max-w-[52ch] font-light text-kitchen-ink-2">
                    {beat.body}
                  </p>
                </div>
              </div>
            ))}
          </div>
        </Section>

        {/* --------------------------------------------------------- what you get */}
        <Section label="What you get" className="py-[clamp(6rem,14.5vh,10.5rem)]">
          <div className="max-w-[40ch]">
            <p
              data-reveal
              className="text-[0.665rem] font-medium tracking-[0.22em] text-kitchen-ink-3 uppercase"
            >
              Included from day one
            </p>
            <h2
              data-reveal
              className="kitchen-display mt-4 text-[clamp(1.7rem,3.1vw,2.5rem)] leading-tight"
            >
              Six things, and no monthly software to learn.
            </h2>
          </div>

          <div className="mt-[clamp(3rem,6vh,4.5rem)] grid grid-cols-1 sm:grid-cols-2">
            {INCLUDED.map((item, index) => (
              <div
                key={item.title}
                data-reveal
                className={`group border-t border-kitchen-hairline py-8 ${
                  index % 2 === 0
                    ? "sm:border-r sm:pr-[clamp(1.5rem,3.2vw,2.75rem)]"
                    : "sm:pl-[clamp(1.5rem,3.2vw,2.75rem)]"
                }`}
              >
                <h3 className="flex items-baseline gap-2.5 text-[clamp(1.06rem,1.5vw,1.24rem)] font-medium">
                  <span
                    className="h-px w-3.5 shrink-0 origin-left scale-x-45 self-center bg-kitchen-ink transition-transform duration-500 group-hover:scale-x-100"
                    aria-hidden="true"
                  />
                  {item.title}
                </h3>
                <p className="mt-2 max-w-[40ch] text-[0.92rem] font-light text-kitchen-ink-2">
                  {item.body}
                </p>
              </div>
            ))}
          </div>
        </Section>

        {/* ------------------------------------------------------------- the band */}
        {/* The one hard value break in the page, and now the way through to
            `/dine`.

            ⚠️ IT USED TO LIST FACTS — "Built in Hyderabad", "By NOKVO AI LLP" —
            and both were already in the footer three screens below, so the band
            was spending the page's only full-bleed black on a duplicate. The
            marketplace is the most persuasive object we have for this reader:
            it is where a guest who has never heard of them finds them, and it
            is the one claim on this page they can go and check for themselves.
            That earns the black.

            The whole band is the link, not a button inside it — a target this
            size should not ask anyone to aim. */}
        <section className="bg-kitchen-invert-bg text-kitchen-invert-ink">
          <Link
            href="/dine"
            className="kitchen-focus group block transition-colors duration-500 hover:bg-kitchen-invert-hover"
          >
            <div className="mx-auto grid max-w-[1200px] grid-cols-1 items-end gap-x-12 gap-y-8 px-[var(--kitchen-gut)] py-[clamp(3.5rem,9vh,6rem)] md:grid-cols-[minmax(0,1fr)_auto]">
              <div data-reveal>
                <p className="text-[0.665rem] font-medium tracking-[0.22em] text-kitchen-invert-ink-2 uppercase">
                  For diners
                </p>
                <h2 className="kitchen-display mt-4 text-[clamp(1.9rem,3.6vw,3rem)] leading-tight">
                  See the kitchens
                  <br />
                  already on it.
                </h2>
                <p className="mt-6 max-w-[46ch] font-light text-kitchen-invert-ink-2">
                  The marketplace is where a guest who has never heard of you
                  finds you — and it is exactly what your listing will look like
                  from their side of the screen.
                </p>
              </div>

              <span
                data-reveal
                className="flex items-center gap-4 text-[0.86rem] font-medium tracking-wide md:justify-self-end"
              >
                Open the marketplace
                <span className="grid size-11 place-items-center rounded-full border border-kitchen-invert-hair text-base transition-transform duration-500 ease-out group-hover:translate-x-1">
                  →
                </span>
              </span>
            </div>
          </Link>
        </section>

        {/* ---------------------------------------------------------------- apply */}
        <Section
          id="apply"
          label="Join the network"
          className="pt-[clamp(5.5rem,13vh,9rem)] pb-[clamp(4rem,9vh,6rem)]"
        >
          <div className="max-w-[40ch]">
            <p
              data-reveal
              className="text-[0.665rem] font-medium tracking-[0.22em] text-kitchen-ink-3 uppercase"
            >
              Onboarding takes about a week
            </p>
            <h2
              data-reveal
              className="kitchen-display mt-4 text-[clamp(1.7rem,3.1vw,2.5rem)] leading-tight"
            >
              Tell us about the kitchen.
            </h2>
            <p data-reveal className="mt-5 font-light text-kitchen-ink-2">
              A rep reads every one of these. If it is a fit, they come to you,
              set the number up in person, and stay on the first night of
              service.
            </p>
          </div>

          <div
            data-reveal
            className="kitchen-glass mt-[clamp(2.75rem,5.5vh,4rem)] max-w-[44rem] rounded-[14px] p-[clamp(1.75rem,4.2vw,3.25rem)]"
          >
            <JoinForm />
          </div>
        </Section>

        {/* ------------------------------------------------------------- asked */}
        {/* Last before the footer on purpose: it catches the reader who has
            been persuaded by the four movements and is now looking for the
            reason to say no. Answering the money question in plain text is
            also what makes this section quotable — an answer engine asked
            "what does NOKVO Dine cost" has one sentence to lift. */}
        <Section
          label="Asked"
          className="pt-[clamp(4rem,9vh,6rem)] pb-[clamp(5.5rem,13vh,9rem)]"
        >
          <h2
            data-reveal
            className="kitchen-display max-w-[22ch] text-[clamp(1.7rem,3.1vw,2.5rem)] leading-tight"
          >
            The questions owners ask first.
          </h2>

          <dl className="mt-[clamp(2.5rem,5.5vh,4rem)] grid grid-cols-1 gap-x-[clamp(1.5rem,3.2vw,2.75rem)] sm:grid-cols-2">
            {FAQ.map((item) => (
              <div
                key={item.q}
                data-reveal
                className="border-t border-kitchen-hairline py-7"
              >
                {/* `dt`/`dd` is the honest element pair for a question and its
                    answer, and `h3` inside the `dt` keeps the heading outline
                    intact — the questions are what a search result shows. */}
                <dt>
                  <h3 className="text-[clamp(1.02rem,1.42vw,1.18rem)] font-medium">
                    {item.q}
                  </h3>
                </dt>
                <dd className="mt-2 max-w-[46ch] text-[0.92rem] font-light text-kitchen-ink-2">
                  {item.a}
                </dd>
              </div>
            ))}
          </dl>
        </Section>
      </main>

      <footer className="border-t border-kitchen-hairline py-12">
        <div className="mx-auto flex max-w-[1200px] flex-col gap-10 px-[var(--kitchen-gut)]">
          {/* ⚠️ BOTH SETS, THOUGH THIS PAGE TALKS TO RESTAURANTS. `/` is the
              front door for everyone since §85 — a diner who followed a link
              here, and Meta's App Review, both arrive at this footer, and
              "we only listed the restaurant ones because the page is for
              restaurants" is not an answer either of them accepts.

              The restaurant agreement is at `/terms`, not under `/legal`,
              because it is SIGNED — an acceptance recorded against a version,
              owned by `app/api/terms.py`. Nobody reading a footer should have
              to know that, so it sits in the column with the rest. */}
          <div className="grid grid-cols-2 gap-x-8 gap-y-9 sm:grid-cols-[repeat(2,minmax(0,14rem))]">
            {[
              {
                heading: "For restaurants",
                links: [
                  { href: "/terms", label: "Terms of service" },
                  { href: "/legal/restaurant-privacy", label: "Privacy policy" },
                  { href: "/legal/restaurant-deletion", label: "Data deletion" },
                ],
              },
              {
                heading: "For diners",
                links: [
                  { href: "/legal/customer-terms", label: "Terms of service" },
                  { href: "/legal/customer-privacy", label: "Privacy policy" },
                  { href: "/legal/customer-deletion", label: "Data deletion" },
                ],
              },
            ].map((column) => (
              <nav key={column.heading} className="flex flex-col gap-3">
                <span className="text-[0.665rem] font-medium tracking-[0.22em] text-kitchen-ink-3 uppercase">
                  {column.heading}
                </span>
                {column.links.map((link) => (
                  <Link
                    key={link.href}
                    href={link.href}
                    className="kitchen-focus w-fit text-[0.8rem] text-kitchen-ink-2 transition-colors duration-300 hover:text-kitchen-ink"
                  >
                    {link.label}
                  </Link>
                ))}
              </nav>
            ))}
          </div>

          <div className="flex flex-col gap-4 border-t border-kitchen-hairline pt-7 text-[0.78rem] text-kitchen-ink-3 sm:flex-row sm:items-baseline sm:justify-between">
            <span>
              NOKVO Dine · a product of NOKVO AI LLP, Hyderabad, Telangana
            </span>
            <span className="flex flex-wrap items-baseline gap-x-6 gap-y-2">
              <a
                href="mailto:support@nokvo.org"
                className="kitchen-focus transition-colors duration-300 hover:text-kitchen-ink"
              >
                support@nokvo.org
              </a>
              <Link
                href="/dine"
                className="kitchen-focus underline decoration-kitchen-hairline-2 underline-offset-4 transition-colors duration-300 hover:text-kitchen-ink"
              >
                See the marketplace
              </Link>
            </span>
          </div>
        </div>
      </footer>
    </>
  );
}
