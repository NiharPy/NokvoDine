"use client";

import Image from "next/image";
import Link from "next/link";
import { useEffect, useState } from "react";
import { Cover } from "@/components/dine/market/Cover";
import { DemoBadge, VegMark } from "@/components/dine/Marks";
import { MapPinIcon, WhatsAppGlyph } from "@/components/dine/Icons";
import { fetchRestaurant, type MenuDish, type RestaurantProfile } from "@/lib/dine/restaurant";
import { whatsappHandoff } from "@/lib/dine/search";
import { formatPaise } from "@/lib/money";
import { useMobileReveal } from "@/lib/dine/motion";

export function RestaurantPage({ slug }: { slug: string }) {
  const [profile, setProfile] = useState<RestaurantProfile | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "missing" | "failed">("loading");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 12000);
    let mounted = true;
    fetchRestaurant(slug, controller.signal)
      .then((result) => {
        if (!mounted) return;
        setProfile(result);
        setState(result ? "ready" : "missing");
      })
      .catch(() => { if (mounted) setState("failed"); })
      .finally(() => clearTimeout(timeout));
    return () => { mounted = false; clearTimeout(timeout); controller.abort(); };
  }, [slug, attempt]);

  return (
    <div className="dine-container dine-restaurant dine-rise">
      <nav aria-label="Breadcrumb" className="dine-restaurant-breadcrumb">
        <Link href="/dine" className="dine-focus">← Explore kitchens</Link>
        {profile && <><span aria-hidden="true">/</span><span aria-current="page">{profile.name}</span></>}
      </nav>
      {state === "ready" && profile ? <Kitchen profile={profile} /> : state === "loading" ? (
        <div className="dine-profile-loading" role="status">
          <span className="sr-only">Loading this kitchen and its menu…</span>
          <div className="dine-skeleton h-12 w-3/4" /><div className="dine-skeleton h-6 w-1/2" /><div className="dine-skeleton h-64 w-full" />
        </div>
      ) : (
        <div className="dine-market-notice" role="status">
          <h1 className="dine-display">{state === "missing" ? "This kitchen isn’t here." : "The kitchen is taking a moment."}</h1>
          <p>{state === "missing" ? "The link may have changed. Explore the other kitchens on NOKVO." : "We couldn’t load its menu just now. Please try again."}</p>
          {state === "failed" && <button type="button" className="dine-primary dine-focus" onClick={() => { setState("loading"); setAttempt(value => value + 1); }}>Try again</button>}
          <Link href="/dine" className="dine-editorial-link dine-focus">Explore kitchens <span aria-hidden="true">↗</span></Link>
        </div>
      )}
    </div>
  );
}

function Kitchen({ profile }: { profile: RestaurantProfile }) {
  const [query, setQuery] = useState("");
  const [vegOnly, setVegOnly] = useState(false);
  const [category, setCategory] = useState("all");
  const dishes = profile.categories.flatMap(group => group.dishes);
  const favourites = dishes.filter(dish => dish.popular);
  const normalized = query.trim().toLocaleLowerCase();
  const filtered = profile.categories
    .filter(group => category === "all" || group.slug === category)
    .map(group => ({ ...group, dishes: group.dishes.filter(dish =>
      (!vegOnly || dish.veg) && [dish.name, dish.description, ...dish.tags].filter(Boolean).join(" ").toLocaleLowerCase().includes(normalized),
    ) })).filter(group => group.dishes.length > 0);
  const phone = profile.is_demo ? null : profile.whatsapp_phone;
  const orderable = Boolean(phone && profile.accepts_orders && profile.open_now !== false);
  const handoff = phone ? whatsappHandoff(phone, `Hi ${profile.name}, I found your menu on NOKVO Dine. I'd like to order.`) : null;
  const hours = profile.hours || (profile.opens_at && profile.closes_at ? `${profile.opens_at} – ${profile.closes_at}` : null);
  const status = !profile.accepts_orders ? "Orders paused" : profile.open_now === true ? "Open now" : profile.open_now === false ? "Closed now" : "Hours not provided";
  const mapQuery = profile.latitude !== null && profile.longitude !== null
    ? `${profile.latitude},${profile.longitude}`
    : profile.address ? [profile.name, profile.address, profile.city].filter(Boolean).join(", ") : null;
  const maps = mapQuery ? `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(mapQuery)}` : null;
  const clearFilters = () => { setQuery(""); setVegOnly(false); setCategory("all"); };

  return (
    <>
      <title>{`${profile.name} — Menu & prices | NOKVO Dine`}</title>
      <section className="dine-restaurant-hero" aria-labelledby="restaurant-name">
        <div className="dine-restaurant-intro">
          <div className="dine-restaurant-status"><span className="dine-eyebrow">{profile.cuisine || "Meet the kitchen"}</span>{profile.is_demo && <DemoBadge />}</div>
          <h1 id="restaurant-name" className="dine-display">{profile.name}</h1>
          <p className="dine-restaurant-area"><MapPinIcon className="size-4" />{[profile.locality, profile.city].filter((value, index, values) => value && values.indexOf(value) === index).join(", ") || "Location details coming soon"}</p>
          <div className="dine-restaurant-facts">
            <span>{profile.open_now === true && profile.accepts_orders && <i aria-hidden="true" />}{status}</span>
            {dishes.length > 0 && <span>{dishes.length} dishes</span>}
            {profile.prep_time_minutes > 0 && <span>~{profile.prep_time_minutes} min preparation</span>}
          </div>
          <div className="dine-restaurant-actions">
            <a href="#restaurant-menu" className="dine-primary dine-focus">Explore the menu <span aria-hidden="true">↓</span></a>
            {handoff && <a href={handoff} target="_blank" rel="noopener noreferrer" className="dine-editorial-link dine-focus"><WhatsAppGlyph className="size-4" />{orderable ? "Order on WhatsApp" : "Message the kitchen"}<span className="sr-only"> (opens in a new tab)</span></a>}
          </div>
          {profile.is_demo ? <p className="dine-restaurant-note">A demo kitchen to explore. Orders are not available.</p> : !phone ? <p className="dine-restaurant-note">WhatsApp ordering is coming soon for this kitchen.</p> : !orderable ? <p className="dine-restaurant-note">{!profile.accepts_orders ? "This kitchen is not taking orders right now." : `The kitchen is closed${profile.opens_at ? `; opens at ${profile.opens_at}` : ""}. You can still explore the menu.`}</p> : null}
        </div>
        <div className="dine-restaurant-cover"><Cover key={profile.cover_image_url} card={profile} featured /></div>
      </section>

      <nav className="dine-restaurant-nav" aria-label="Explore this kitchen">
        <a href="#restaurant-menu" className="dine-focus">Menu</a>
        {(profile.tags.length > 0 || favourites.length > 0) && <a href="#restaurant-specialties" className="dine-focus">Specialties</a>}
        <a href="#restaurant-location" className="dine-focus">Location &amp; hours</a>
        {profile.gallery_image_urls.length > 0 && <a href="#restaurant-photos" className="dine-focus">Photos</a>}
      </nav>

      <div className="dine-restaurant-content">
        <section id="restaurant-menu" className="dine-restaurant-menu" aria-labelledby="menu-heading">
          <div className="dine-menu-heading"><div><p className="dine-eyebrow">From the kitchen</p><h2 id="menu-heading" className="dine-display">The menu.</h2></div><span>{dishes.length} dishes</span></div>
          <div className="dine-menu-tools">
            <label className="dine-market-search"><span className="sr-only">Search this menu</span><input type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="Find a dish or flavour" /></label>
            <button type="button" className="dine-filter dine-focus" aria-pressed={vegOnly} onClick={() => setVegOnly(value => !value)}><span aria-hidden="true"><VegMark veg /></span> Veg only</button>
          </div>
          {profile.categories.length > 0 && <div className="dine-menu-categories" role="group" aria-label="Menu categories">
            <button type="button" className="dine-filter dine-focus" aria-pressed={category === "all"} onClick={() => setCategory("all")}>All dishes</button>
            {profile.categories.map(group => <button key={group.slug} type="button" className="dine-filter dine-focus" aria-pressed={category === group.slug} onClick={() => setCategory(group.slug)}>{group.title}</button>)}
          </div>}
          <p className="dine-menu-pricing">Menu prices are per dish. Customizations, taxes and delivery are confirmed with the kitchen before payment.</p>
          <span className="sr-only" role="status">{filtered.reduce((sum, group) => sum + group.dishes.length, 0)} dishes in this selection.</span>
          {filtered.length > 0 ? filtered.map(group => <section key={`${group.slug}-${vegOnly}`} className="dine-menu-group dine-menu-transition" aria-label={group.title}>
            <h3 className="dine-display">{group.title}<span>{group.dishes.length}</span></h3>
            <div className="dine-menu-dishes">{group.dishes.map((dish, index) => <Dish key={dish.id} dish={dish} profile={profile} orderable={orderable} index={index} />)}</div>
          </section>) : <div className="dine-menu-empty" role="status"><h3 className="dine-display">{dishes.length ? "A different craving, perhaps?" : "A little something is cooking."}</h3><p>{dishes.length ? "No dishes match this selection." : "This kitchen has no available dishes published right now. Check back for its menu."}</p>{dishes.length > 0 && <button type="button" className="dine-editorial-link dine-focus" onClick={clearFilters}>Clear filters</button>}</div>}
        </section>

        <aside className="dine-restaurant-details" aria-label="About this kitchen">
          {(profile.tags.length > 0 || favourites.length > 0) && <section id="restaurant-specialties" className="dine-restaurant-detail">
            <p className="dine-eyebrow">Get to know the kitchen</p><h2 className="dine-display">Specialties.</h2>
            {profile.tags.length > 0 && <div className="dine-restaurant-tags">{profile.tags.map(tag => <span key={tag}>{tag.replaceAll("-", " ")}</span>)}</div>}
            {favourites.length > 0 && <><p className="dine-detail-label">Kitchen favourites</p><ul className="dine-favourite-list">{favourites.map(dish => <li key={dish.id}><span>{dish.name}</span><span>{dish.option_groups.length > 0 ? "Base " : ""}{formatPaise(dish.price_paise)}</span></li>)}</ul></>}
          </section>}
          <section id="restaurant-location" className="dine-restaurant-detail">
            <p className="dine-eyebrow">A place for good food</p><h2 className="dine-display">Find the kitchen.</h2>
            <dl className="dine-restaurant-info">
              <div><dt>Kitchen location</dt><dd>{profile.address || profile.locality || "The kitchen hasn’t shared its address yet."}{profile.city && <span>{profile.city}</span>}</dd></div>
              <div><dt>Opening hours</dt><dd>{hours || "Hours haven’t been published yet."}{hours && <span>{profile.timezone.replaceAll("_", " ")}</span>}</dd></div>
              {profile.area && <div><dt>Delivery area</dt><dd>{profile.area}</dd></div>}
            </dl>
            {maps && <a href={maps} target="_blank" rel="noopener noreferrer" className="dine-editorial-link dine-focus">View on Google Maps <span aria-hidden="true">↗</span><span className="sr-only"> (opens in a new tab)</span></a>}
          </section>
        </aside>
      </div>
      {profile.gallery_image_urls.length > 0 && <section id="restaurant-photos" className="dine-restaurant-gallery" aria-labelledby="photos-heading"><p className="dine-eyebrow">A closer look</p><h2 id="photos-heading" className="dine-display">Inside {profile.name}.</h2><div>{profile.gallery_image_urls.map((src, index) => <KitchenPhoto key={`${src}-${index}`} src={src} alt={`${profile.name}, kitchen photo ${index + 1}`} />)}</div></section>}
    </>
  );
}

function Dish({ dish, profile, orderable, index }: { dish: MenuDish; profile: RestaurantProfile; orderable: boolean; index: number }) {
  const reveal = useMobileReveal<HTMLElement>((index % 3) * 40);
  const customizable = dish.option_groups.length > 0;
  const optionsAvailable = dish.option_groups.every(group => group.options.filter(option => option.available).length >= group.min_select);
  const href = orderable && optionsAvailable && profile.whatsapp_phone
    ? whatsappHandoff(profile.whatsapp_phone, `Hi ${profile.name}, I'd like to order ${dish.name}. (Found your menu on NOKVO Dine.)`) : null;
  return <article ref={reveal} className="dine-menu-dish" id={`dish-${dish.id}`}>
    <div className="dine-menu-dish-main">
      <div className="dine-menu-dish-copy">
        <div className="dine-menu-dish-labels"><VegMark veg={dish.veg} />{dish.popular && <span>Kitchen favourite</span>}{dish.spice && <span>{dish.spice === "none" ? "No spice" : `${dish.spice} spice`}</span>}</div>
        <h4>{dish.name}</h4><p className="dine-menu-dish-price">{customizable && <span>Base price </span>}{formatPaise(dish.price_paise)}</p>
        {dish.description && <p className="dine-menu-dish-description">{dish.description}</p>}
        {dish.tags.length > 0 && <p className="dine-menu-dish-tags">{dish.tags.join(" · ")}</p>}
        {href && <a href={href} target="_blank" rel="noopener noreferrer" className="dine-menu-dish-order dine-focus">Order this dish <span aria-hidden="true">↗</span><span className="sr-only"> on WhatsApp (opens in a new tab)</span></a>}
        {!optionsAvailable && <p className="dine-restaurant-note">Required options are currently unavailable.</p>}
      </div>
      {dish.image_url && <KitchenPhoto src={dish.image_url} alt={dish.name} />}
    </div>
    {customizable && <details className="dine-menu-options"><summary className="dine-focus">Options &amp; add-on prices</summary>{dish.option_groups.map((group, index) => <div key={index}><p>{group.title} <span>{group.min_select > 0 ? `Choose ${group.min_select === group.max_select ? group.min_select : `${group.min_select}–${group.max_select}`}` : `Optional · up to ${group.max_select}`}</span></p><ul>{group.options.map((option, optionIndex) => <li key={optionIndex}><span>{option.name}{!option.available && " · Sold out"}</span><span>{option.price_delta_paise === 0 ? "Included" : `${option.price_delta_paise > 0 ? "+" : "−"}${formatPaise(Math.abs(option.price_delta_paise))}`}</span></li>)}</ul></div>)}</details>}
  </article>;
}

function KitchenPhoto({ src, alt }: { src: string; alt: string }) {
  const [failed, setFailed] = useState(false);
  const reveal = useMobileReveal<HTMLDivElement>();
  return <div ref={reveal} className="dine-restaurant-photo">{failed ? <span>Photo unavailable</span> : <Image src={src} alt={alt} fill sizes="(max-width: 760px) 45vw, 360px" className="object-cover" onError={() => setFailed(true)} />}</div>;
}
