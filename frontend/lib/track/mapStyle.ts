/**
 * How the tracking map is painted.
 *
 * ⚠️ THE SAME PALETTE AS THE STATIC FALLBACK, IN THE OTHER FORMAT. The Static
 * Maps proxy in `backend/app/api/self_delivery.py` carries these rules as
 * pipe-delimited `style=` strings because that is the only form that API takes;
 * the JavaScript API takes JSON. They are one design and have to be changed
 * together — a diner who loses the interactive map mid-delivery should fall
 * back to a picture that looks like the map they were just using.
 *
 * ⚠️ AND INLINE STYLES MEAN NO MAP ID, WHICH IS A CONFIGURATION DECISION. The
 * `styles` array is ignored on a map created with a `mapId` — cloud styling
 * takes over — and a Map ID is a second thing to create, name and carry in an
 * environment variable before anybody sees a map at all. One API key, and the
 * map already looks right.
 */

type MapStyle = google.maps.MapTypeStyle[];

/** Restraint, not decoration: the markers drawn on top are the subject, and
 *  Google's default pin for every dentist along the route competes with them
 *  at the same size and saturation. */
const QUIET: MapStyle = [
  { featureType: "poi", elementType: "labels", stylers: [{ visibility: "off" }] },
  { featureType: "transit", stylers: [{ visibility: "off" }] },
  {
    featureType: "administrative",
    elementType: "labels",
    stylers: [{ visibility: "off" }],
  },
];

/** Warm paper, because everything else on the page is. Google's default is a
 *  cool blue-grey, and a map that belongs to a different design system is the
 *  thing that reads as "bad UI" before anybody can say why. */
export const DAY: MapStyle = [
  ...QUIET,
  { elementType: "geometry", stylers: [{ color: "#f4efe6" }] },
  { elementType: "labels.text.fill", stylers: [{ color: "#7b7166" }] },
  { elementType: "labels.text.stroke", stylers: [{ color: "#f7f3eb" }] },
  { featureType: "road", elementType: "geometry", stylers: [{ color: "#ffffff" }] },
  { featureType: "road.arterial", elementType: "geometry", stylers: [{ color: "#fdf8ef" }] },
  { featureType: "road.highway", elementType: "geometry", stylers: [{ color: "#f6e6c8" }] },
  { featureType: "water", elementType: "geometry", stylers: [{ color: "#d9e3e0" }] },
  { featureType: "landscape", elementType: "geometry", stylers: [{ color: "#eee8dc" }] },
];

/** The same map at night. The page runs on a warm charcoal ground in dark mode,
 *  and a bright white rectangle in the middle of it is the single ugliest thing
 *  a dark layout can contain. */
export const NIGHT: MapStyle = [
  ...QUIET,
  { elementType: "geometry", stylers: [{ color: "#242021" }] },
  { elementType: "labels.text.fill", stylers: [{ color: "#9a9086" }] },
  { elementType: "labels.text.stroke", stylers: [{ color: "#242021" }] },
  { featureType: "road", elementType: "geometry", stylers: [{ color: "#332e2c" }] },
  { featureType: "road.arterial", elementType: "geometry", stylers: [{ color: "#3d3734" }] },
  { featureType: "road.highway", elementType: "geometry", stylers: [{ color: "#4a423d" }] },
  { featureType: "water", elementType: "geometry", stylers: [{ color: "#1a1718" }] },
  { featureType: "landscape", elementType: "geometry", stylers: [{ color: "#2b2725" }] },
];
