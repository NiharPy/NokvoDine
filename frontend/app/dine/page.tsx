import JsonLd from "@/components/seo/JsonLd";
import MarketShell from "@/components/dine/market/MarketShell";
import {
  breadcrumbs,
  graph,
  organization,
  service,
  webPage,
  website,
  type Faq,
} from "@/lib/seo/schema";

const TITLE = "Order food on WhatsApp in Hyderabad — NOKVO Dine";
const DESCRIPTION =
  "Find kitchens near you in Hyderabad and order on WhatsApp — no app to install. Delivery quoted before you pay, and a tracking link that knows where your rider is.";

// FAQs are revealed after the location choice; they are not advertised as
// structured FAQ content in the initial, location-gated response.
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
    a: "The restaurant's own rider. No courier company is involved, so the kitchen that cooked your food is the one that brings it. Delivery is charged by distance — the kitchen sets a rate per kilometre — and the exact amount is shown once you share your address, before you pay.",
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
    body: "Explore nearby kitchens, their cuisines and starting prices. Check opening hours, then find something that sounds like you.",
  },
  {
    title: "Order in WhatsApp",
    body: "Say hello on the kitchen’s own WhatsApp. Ask about the menu, tell it how you like your food, and order in your own words.",
  },
  {
    title: "Watch it come to you",
    body: "See your delivery fee before you pay. Once the kitchen accepts, follow your order all the way to the door.",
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
        ])}
      />

      <MarketShell>
        <section className="dine-container dine-information" aria-label="About ordering with NOKVO">
          <div className="dine-information-intro">
            <h2 className="dine-display">Your favourite kitchen.<br />One conversation away.</h2>
            <p>NOKVO Dine brings Hyderabad&rsquo;s kitchens to your WhatsApp.
              Find something you like, say hello, and order in your own words.
              No extra app. No new account. Just a good meal on its way.</p>
          </div>
          <ol className="dine-ordering-steps" aria-label="How ordering works">
            {STEPS.map((step, index) => (
              <li key={step.title}>
                <span>{String(index + 1).padStart(2, "0")}</span>
                <h3>{step.title}</h3><p>{step.body}</p>
              </li>
            ))}
          </ol>
          <div className="dine-faq">
            <div><p className="dine-eyebrow">Before you order</p><h2 className="dine-display">A few good questions.</h2></div>
            <div>
              {FAQ.map((item) => (
                <details key={item.q}>
                  <summary className="dine-focus">{item.q}</summary>
                  <p>{item.a}</p>
                </details>
              ))}
            </div>
          </div>
          <footer className="dine-footer">
            <p>NOKVO Dine · NOKVO AI LLP<br />Made in Hyderabad, Telangana.</p>
            <a className="dine-focus" href="mailto:support@nokvo.org">support@nokvo.org ↗</a>
          </footer>
        </section>
      </MarketShell>
    </>
  );
}
