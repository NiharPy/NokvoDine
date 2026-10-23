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

/** The order journey, from discovery to restaurant-run delivery. */
const NIGHT = [
  {
    who: "Discovery",
    title: "Reach diners who have not tried you yet",
    body: "Diners explore nearby restaurants on Dine or ask its food assistant for a dish, cuisine or meal that fits their budget. Your menu gives them a reason to choose you, even if they have never heard your name.",
  },
  {
    who: "Ordering",
    title: "Turn a conversation into an order",
    body: "On your restaurant's WhatsApp number, the assistant answers menu questions, handles portions and add-ons, and builds the order with your prices. Customers can order in English, Hindi or Telugu, and you can step into the conversation when needed.",
  },
  {
    who: "The kitchen",
    title: "Keep service under your control",
    body: "Orders arrive in your restaurant console, ready to accept or reject. Set your opening hours, preparation time and order capacity, then mark food ready as it leaves the kitchen. Unaccepted orders time out so customers are not left waiting indefinitely.",
  },
  {
    who: "Delivery",
    title: "Send it with your own riders",
    body: "Your restaurant handles delivery. Set your delivery area and rate, assign your rider, and keep the diner informed as the order moves from kitchen to doorstep. Delivery charges are shown at checkout before payment.",
  },
];

const INCLUDED = [
  {
    title: "A place to be discovered",
    body: "Your restaurant and menu appear on Dine, where nearby diners can browse kitchens and ask for food recommendations. Discovery brings your food into the conversation before a customer knows your number.",
  },
  {
    title: "Ordering on your own number",
    body: "Connect WhatsApp Business through Meta and let the assistant take menu questions and orders. Keep using your WhatsApp Business app and reply personally when a customer needs you.",
  },
  {
    title: "A menu you can keep current",
    body: "Add dishes, prices, portions and extras, or import an existing menu. Update availability as your kitchen changes, so the assistant works from the menu you actually serve.",
  },
  {
    title: "One place to manage service",
    body: "Accept orders, manage preparation and track restaurant-run delivery from your console. Your hours and capacity settings help you keep the rush manageable.",
  },
  {
    title: "A direct customer connection",
    body: "Give regulars your restaurant's WhatsApp number and Dine listing. Their next order can begin with a message to you, and your team can pick up the conversation whenever it needs a personal touch.",
  },
  {
    title: "More ways to bring diners back",
    body: "Eligible plans add WhatsApp marketing and customer activity analytics, with reminders and additional visibility on longer terms. Campaigns reach opted-in customers; available features and campaign charges depend on your plan.",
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
 * Prices and plan eligibility follow `models/plan.py`; payment timing follows
 * the current onboarding checkout. Delivery is restaurant-run.
 */
const FAQ: readonly Faq[] = [
  {
    q: "How does Dine help new customers find me?",
    a: "Dine has a restaurant discovery marketplace and a food assistant. Diners can explore nearby kitchens or ask for food by dish, cuisine and budget. They can find your listing without already having your WhatsApp number. Eligible longer-term plans also include additional visibility and priority recommendations for relevant searches.",
  },
  {
    q: "Do I have to stop using delivery apps?",
    a: "No. You can keep your existing sales channels and use Dine for discovery and direct orders. Share your Dine listing and restaurant WhatsApp number with regulars while new diners find you through the marketplace.",
  },
  {
    q: "Do I need a new phone number?",
    a: "You can connect an existing WhatsApp Business number and continue using the app on your phone. Our team helps the owner connect the number through Meta during setup.",
  },
  {
    q: "Can I still reply to customers myself?",
    a: "Yes. Reply from your WhatsApp Business app and the assistant pauses, giving you room to help the customer personally. It resumes after the handover window.",
  },
  {
    q: "What does NOKVO Dine cost?",
    a: "Nothing until 1 January 2027: onboard before that date and you pay no subscription until then, however early you join. After that every plan costs ₹7,500 per month, with no Dine commission on food orders, and plan length changes the commitment and included features rather than the monthly price. Delivery, applicable taxes, payment processing and paid campaigns are separate from the subscription and are not covered by the free period.",
  },
  {
    q: "How do orders reach my kitchen?",
    a: "Orders appear in your restaurant console for acceptance. You can accept or reject, manage preparation and mark orders ready. Your opening hours, acceptance window and capacity settings control what the kitchen takes on.",
  },
  {
    q: "Who delivers the food?",
    a: "Your restaurant delivers with its own riders. You set the delivery area and rate during setup, and the diner sees the delivery charge before paying. Dine helps you assign riders and track delivery progress.",
  },
  {
    q: "Does it understand Telugu and Hindi?",
    a: "Yes. The assistant answers in the language and script the diner wrote in — Telugu script, Devanagari, or romanised Hinglish — rather than pushing everyone into English.",
  },
  {
    q: "What do I need to get started?",
    a: "Have your menu, restaurant and owner details, business documents, bank details and WhatsApp Business number ready. We help you choose a plan, set up payment, connect WhatsApp and prepare the menu. The owner accepts the restaurant terms before the kitchen goes live. Timing depends on document readiness and account setup.",
  },
  {
    q: "Can I try Dine before paying for a plan?",
    a: "Yes — the price is ₹0 until 1 January 2027. Onboard before that date and you pay nothing until then, however early you join, with no card and no payment setup to start. It is available once per restaurant, and on 1 January 2027 new orders pause until a paid plan is activated.",
  },
  {
    q: "Can I send offers and reminders?",
    a: "Marketing and customer activity analytics are available on plans of three months or longer. Plans of six months or longer also include order reminders. Messages go to eligible customers who have opted in, and paid campaigns show their cost before you send.",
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
            name: "NOKVO Dine | Restaurant Discovery & WhatsApp Ordering",
            description:
              "Get discovered by nearby diners and take orders on your own WhatsApp number. NOKVO Dine brings restaurant discovery and direct ordering together in Hyderabad.",
          }),
          service({
            name: "Restaurant discovery and WhatsApp ordering",
            description:
              "Restaurant discovery, AI-assisted WhatsApp ordering, kitchen order management and restaurant-run delivery for kitchens in Hyderabad.",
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
                Restaurant discovery + WhatsApp ordering
              </p>
              <h1
                data-reveal
                className="kitchen-display mt-6 text-5xl leading-[1.1] text-kitchen-ink sm:text-6xl lg:text-7xl"
              >
                NOKVO Dine
              </h1>
              <p data-reveal className="mt-6 max-w-[24ch] text-2xl leading-snug text-kitchen-ink sm:text-3xl">
                Get discovered. Take orders on WhatsApp.
              </p>
              <p
                data-reveal
                className="mt-8 max-w-[34ch] text-[clamp(1.03rem,1.35vw,1.22rem)] leading-relaxed font-light text-kitchen-ink-2"
              >
                Help new diners find your food on Dine. Let regulars order on
                your own WhatsApp number, with an AI assistant that knows your
                menu. Build your restaurant&apos;s direct business with no Dine
                commission on food orders.
              </p>
              <div data-reveal className="mt-10 flex flex-wrap items-center gap-6">
                <a
                  href="#apply"
                  className="kitchen-focus group inline-flex items-center gap-2.5 rounded-[3px] border border-kitchen-ink bg-kitchen-ink px-6 py-3 text-[0.86rem] font-medium tracking-wide text-kitchen-paper transition-opacity duration-300 hover:opacity-80"
                >
                  Get started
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
                  How Dine works
                </a>
              </div>
              <p data-reveal className="mt-5 text-sm text-kitchen-ink-3">
                Free until 1 January 2027, then ₹7,500/month · Restaurant
                onboarding in Hyderabad
              </p>
            </div>

            <div data-reveal>
              <Thread />
            </div>
          </div>
        </section>

        {/* --------------------------------------------------- a night, end to end */}
        <Section
          id="night"
          label="How Dine works"
          className="py-[clamp(6rem,14.5vh,10.5rem)]"
        >
          <div className="max-w-[40ch]">
            <p
              data-reveal
              className="text-[0.665rem] font-medium tracking-[0.22em] text-kitchen-ink-3 uppercase"
            >
              From first discovery to the next order
            </p>
            <h2
              data-reveal
              className="kitchen-display mt-4 text-[clamp(1.7rem,3.1vw,2.5rem)] leading-tight"
            >
              A new diner today.
              <br />
              Your regular tomorrow.
            </h2>
            <p data-reveal className="mt-5 font-light text-kitchen-ink-2">
              Give customers two ways to reach you: discover your restaurant
              on Dine, or message your business directly on WhatsApp. Your team
              stays in control of the food, the service and the delivery.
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
              Built for your restaurant
            </p>
            <h2
              data-reveal
              className="kitchen-display mt-4 text-[clamp(1.7rem,3.1vw,2.5rem)] leading-tight"
            >
              Get found. Take orders. Keep in touch.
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
                  Discovery is part of Dine
                </p>
                <h2 className="kitchen-display mt-4 text-[clamp(1.9rem,3.6vw,3rem)] leading-tight">
                  Your next customer
                  <br />
                  could find you here.
                </h2>
                <p className="mt-6 max-w-[46ch] font-light text-kitchen-invert-ink-2">
                  A WhatsApp number helps people who already know you order.
                  Dine also gives people who do not know you a place to find
                  your food. Explore the marketplace from a diner&apos;s side.
                </p>
              </div>

              <span
                data-reveal
                className="flex items-center gap-4 text-[0.86rem] font-medium tracking-wide md:justify-self-end"
              >
                Explore Dine
                <span className="grid size-11 place-items-center rounded-full border border-kitchen-invert-hair text-base transition-transform duration-500 ease-out group-hover:translate-x-1">
                  →
                </span>
              </span>
            </div>
          </Link>
        </section>

        <Section label="Pricing" className="py-[clamp(4rem,9vh,6rem)]">
          <div data-reveal className="max-w-[52ch]">
            <h2 className="kitchen-display text-3xl leading-tight sm:text-4xl">
              Free until 1 January 2027. Then ₹7,500 a month, with no Dine
              order commission.
            </h2>
            <p className="mt-5 font-light text-kitchen-ink-2">
              Onboard any time before 1 January 2027 and you pay nothing until
              that date — however early you join. No card and no payment setup
              to start. It is available once per restaurant.
            </p>
            <p className="mt-5 font-light text-kitchen-ink-2">
              After that, choose a term from one to twelve months. Every plan
              has the same monthly price; longer commitments add marketing,
              reminders or visibility benefits.
            </p>
            <p className="mt-4 text-sm text-kitchen-ink-3">
              Delivery, applicable taxes, payment processing and paid campaigns
              are separate from the subscription, and are not covered by the
              free period.
            </p>
          </div>
        </Section>

        {/* ---------------------------------------------------------------- apply */}
        <Section
          id="apply"
          label="Get started"
          className="pt-[clamp(5.5rem,13vh,9rem)] pb-[clamp(4rem,9vh,6rem)]"
        >
          <div className="max-w-[40ch]">
            <p
              data-reveal
              className="text-[0.665rem] font-medium tracking-[0.22em] text-kitchen-ink-3 uppercase"
            >
              For restaurants in Hyderabad
            </p>
            <h2
              data-reveal
              className="kitchen-display mt-4 text-[clamp(1.7rem,3.1vw,2.5rem)] leading-tight"
            >
              Put your restaurant on Dine.
            </h2>
            <p data-reveal className="mt-5 font-light text-kitchen-ink-2">
              Share a few details and our team will contact you on WhatsApp.
              We will walk you through your plan, business documents, menu and
              WhatsApp connection, so you know what is needed to start taking
              orders.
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
