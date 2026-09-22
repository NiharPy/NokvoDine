"""Every word the platform bot says, in every register it says it in.

In one file because it is the whole product surface for this number, and a
sentence a diner reads should not have to be found inside a control flow to be
changed.

⚠️ Meta's LIMITS ARE HARD AND SILENT. `whatsapp_api.py` records that the
interactive types truncate past them with no error and nothing on the diner's
phone to say so, so the ones that bite here are stated beside the strings:

    button title      20 characters
    list row title    24 characters
    header            60 characters
    interactive body  1024 characters

⚠️ AND INDIC SCRIPT IS WHERE THAT STOPS BEING COMFORTABLE. "Browse cravings" is
15 characters; a Telugu button is written in a script whose combining marks each
count, so a translation that reads as short can measure long. Every button and
row title here is asserted against its limit at import — see `_LIMITS` at the
foot of this module. A truncated button is a button that reads as a typo, and
finding out from a diner is the expensive way.

⚠️ HAND-WRITTEN, NOT TRANSLATED AT RUNTIME. `app/chat/voice.py:_REFUSALS`
already set this precedent for the same reason: these strings are fixed, short,
and read by strangers as the first thing this product ever says to them. A model
translating them per message would spend tokens to make them vary, and
`app/chat/language.py` exists because models drift between scripts when left to
infer one. The model's job on this surface is the sentences that cannot be
written in advance; these can.

THE REGISTERS are `app/router/normalize.py:detect_language`'s tags, so no
mapping is needed between what was detected and what is looked up:

    en      English
    hi      Hindi, Devanagari
    te      Telugu, Telugu script
    hi-en   romanised Hinglish
    te-en   romanised Tenglish

Anything else — `und`, `mx`, `mixed`, or a tag added later — resolves to `en`.
`app/chat/language.py:LANGUAGES` makes the same choice and for the same reason:
English is the only one of these a diner is certain to share.
"""

from __future__ import annotations

#: 60 max. Says whose number this is, which is the one thing a stranger
#: receiving a WhatsApp message from an unknown number wants to know first. Not
#: translated: it is a name.
HEADER = "NOKVO Dine"

DEFAULT_LANGUAGE = "en"


# --------------------------------------------------------------- the strings
#
# Keyed by register, then by name. One dict rather than five files so a missing
# translation is visible by reading down a column, and so `_assert_complete`
# below can prove there are none.

_STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "greeting": (
            "Hey 👋 I'm NOKVO Dine.\n\n"
            "Tell me what you're in the mood for — *biryani*, *dosa*, "
            "*something spicy* — or just ask me what's good near you. You can "
            "send a voice note if that's easier.\n\n"
            "What are you hungry for?"
        ),
        "nearby_button": "Near me",
        "discover_button": "Find a place",
        "orders_button": "My orders",
        "ask_location": (
            "Share your location and I'll tell you what's good around you — "
            "what they cook, how far they are, and who's actually open right "
            "now."
        ),
        "ask_location_for": (
            "*{terms}* — good shout. Share your location and I'll find who "
            "does it best near you."
        ),
        "picks_terms": "Best *{terms}* within {radius:g} km of you:",
        "picks_plain": "Here's what's good within {radius:g} km of you:",
        "picks_tail": (
            "\n\nTap any of them to open their WhatsApp — your message is "
            "already written, you just hit send."
        ),
        "nothing_nearby": (
            "Nothing within {radius:g} km of you just yet — we're still "
            "signing kitchens up around you.\n\nTry a different dish, or tap "
            "*{orders}* to reorder something you already know you like."
        ),
        "discover_body": (
            "Here's what's cooking near you 👇\n\n{url}\n\n"
            "Tap whichever one tempts you and I'll drop you into their "
            "WhatsApp with the message already typed — you just hit send."
        ),
        "orders_body": (
            "Everything you've ordered, newest first — each one with an "
            "invoice you can download:\n\n{url}\n\n"
            "_That link is just for you, and it stops working in an hour. Tap "
            "*{orders}* any time for a fresh one._"
        ),
        "shortcut_section": "Popular right now",
        "shortcut_body": (
            "Fancy something else? Pick one and I'll search the same spot."
        ),
        "shortcut_button": "Browse cravings",
        "owner": (
            "Are you a restaurant? 🍳 We'd love to have you. Sign up here and "
            "you'll be taking WhatsApp orders the same day:\n\n{url}"
        ),
        "voice_unclear": (
            "I couldn't quite catch that. Say it again, or type what you're "
            "hungry for."
        ),
        "voice_too_long": (
            "That note was a bit long for me — try again under {seconds} "
            "seconds, or just type it."
        ),
        "voice_unavailable": (
            "I couldn't listen to that one. Type what you're in the mood for "
            "and I'll find it."
        ),
        "r_biryani": "Biryani",
        "r_dosa": "Dosa & idli",
        "r_pizza": "Pizza",
        "r_burger": "Burgers",
        "r_chinese": "Chinese",
        "r_thali": "Thali & meals",
        "r_dessert": "Dessert",
        "r_veg": "Vegetarian",
    },
    "hi": {
        "greeting": (
            "नमस्ते 👋 मैं NOKVO Dine हूँ।\n\n"
            "बताइए आपका मन क्या खाने का है — *बिरयानी*, *डोसा*, *कुछ चटपटा* — "
            "या पूछ लीजिए आपके आसपास क्या अच्छा है। आसान लगे तो वॉइस नोट भी "
            "भेज सकते हैं।\n\n"
            "आज क्या खाने का मन है?"
        ),
        "nearby_button": "मेरे आसपास",
        "discover_button": "जगह ढूँढें",
        "orders_button": "मेरे ऑर्डर",
        "ask_location": (
            "अपनी लोकेशन भेजिए और मैं बताऊँगा आपके आसपास क्या अच्छा है — क्या "
            "बनाते हैं, कितनी दूर हैं, और अभी कौन खुला है।"
        ),
        "ask_location_for": (
            "*{terms}* — बढ़िया चुनाव। अपनी लोकेशन भेजिए और मैं ढूँढता हूँ कि "
            "आपके पास इसे सबसे अच्छा कौन बनाता है।"
        ),
        "picks_terms": "आपसे {radius:g} किमी के अंदर सबसे अच्छी *{terms}*:",
        "picks_plain": "आपसे {radius:g} किमी के अंदर यह अच्छा है:",
        "picks_tail": (
            "\n\nकिसी पर भी टैप कीजिए, उनका WhatsApp खुल जाएगा — मैसेज पहले से "
            "लिखा है, आपको बस भेजना है।"
        ),
        "nothing_nearby": (
            "आपसे {radius:g} किमी के अंदर अभी कुछ नहीं है — हम आपके इलाके में "
            "रसोइयाँ जोड़ रहे हैं।\n\nकोई दूसरी डिश आज़माइए, या *{orders}* पर "
            "टैप करके वही मँगवाइए जो आपको पहले से पसंद है।"
        ),
        "discover_body": (
            "आपके आसपास क्या पक रहा है 👇\n\n{url}\n\n"
            "जो पसंद आए उस पर टैप कीजिए, मैं आपको उनके WhatsApp पर पहुँचा "
            "दूँगा — मैसेज पहले से लिखा होगा, आपको बस भेजना है।"
        ),
        "orders_body": (
            "आपके सभी ऑर्डर, नए पहले — हर एक के साथ इनवॉइस जो आप डाउनलोड कर "
            "सकते हैं:\n\n{url}\n\n"
            "_यह लिंक सिर्फ़ आपके लिए है और एक घंटे में बंद हो जाएगा। नया चाहिए "
            "तो कभी भी *{orders}* पर टैप कीजिए।_"
        ),
        "shortcut_section": "अभी लोकप्रिय",
        "shortcut_body": "कुछ और? एक चुनिए, मैं उसी जगह पर ढूँढता हूँ।",
        "shortcut_button": "और विकल्प",
        "owner": (
            "आप रेस्टोरेंट चलाते हैं? 🍳 हमें ख़ुशी होगी। यहाँ साइन अप कीजिए और "
            "उसी दिन से WhatsApp पर ऑर्डर लेना शुरू कीजिए:\n\n{url}"
        ),
        "voice_unclear": (
            "मुझे ठीक से सुनाई नहीं दिया। फिर से बोलिए, या टाइप कर दीजिए कि "
            "क्या खाने का मन है।"
        ),
        "voice_too_long": (
            "वह नोट थोड़ा लंबा था — {seconds} सेकंड से कम में फिर भेजिए, या "
            "टाइप कर दीजिए।"
        ),
        "voice_unavailable": (
            "मैं उसे सुन नहीं पाया। टाइप कर दीजिए कि क्या खाने का मन है, मैं "
            "ढूँढ देता हूँ।"
        ),
        "r_biryani": "बिरयानी",
        "r_dosa": "डोसा और इडली",
        "r_pizza": "पिज़्ज़ा",
        "r_burger": "बर्गर",
        "r_chinese": "चाइनीज़",
        "r_thali": "थाली",
        "r_dessert": "मिठाई",
        "r_veg": "शाकाहारी",
    },
    "te": {
        "greeting": (
            "నమస్కారం 👋 నేను NOKVO Dine.\n\n"
            "మీకు ఏం తినాలని ఉందో చెప్పండి — *బిర్యానీ*, *దోస*, *కారంగా ఏదైనా* "
            "— లేదా మీ దగ్గర ఏం బాగుంటుందో అడగండి. సులువుగా ఉంటే వాయిస్ నోట్ "
            "కూడా పంపవచ్చు.\n\n"
            "ఈరోజు ఏం తినాలని ఉంది?"
        ),
        "nearby_button": "నా దగ్గర",
        "discover_button": "చోటు వెతకండి",
        "orders_button": "నా ఆర్డర్లు",
        "ask_location": (
            "మీ లొకేషన్ పంపండి, మీ చుట్టుపక్కల ఏం బాగుంటుందో చెప్తాను — ఏం "
            "వండుతారు, ఎంత దూరం, ఇప్పుడు ఎవరు తెరిచి ఉన్నారు."
        ),
        "ask_location_for": (
            "*{terms}* — మంచి ఎంపిక. మీ లొకేషన్ పంపండి, మీ దగ్గర దాన్ని బాగా "
            "చేసేది ఎవరో వెతికి పెడతాను."
        ),
        "picks_terms": "మీకు {radius:g} కి.మీ. లోపల ఉత్తమ *{terms}*:",
        "picks_plain": "మీకు {radius:g} కి.మీ. లోపల ఇవి బాగుంటాయి:",
        "picks_tail": (
            "\n\nఏదైనా ఒకటి నొక్కండి, వారి WhatsApp తెరుచుకుంటుంది — మెసేజ్ "
            "ముందే రాసి ఉంటుంది, మీరు పంపితే చాలు."
        ),
        "nothing_nearby": (
            "మీకు {radius:g} కి.మీ. లోపల ఇప్పటికి ఏమీ లేదు — మీ ప్రాంతంలో "
            "వంటశాలలు చేరుస్తున్నాం.\n\nవేరే వంటకం ప్రయత్నించండి, లేదా "
            "*{orders}* నొక్కి మీకు ఇష్టమైనది మళ్లీ ఆర్డర్ చేయండి."
        ),
        "discover_body": (
            "మీ దగ్గర ఏం వండుతున్నారో చూడండి 👇\n\n{url}\n\n"
            "నచ్చినది నొక్కండి, వారి WhatsApp కి తీసుకెళ్తాను — మెసేజ్ ముందే "
            "రాసి ఉంటుంది, మీరు పంపితే చాలు."
        ),
        "orders_body": (
            "మీ ఆర్డర్లన్నీ, కొత్తవి ముందు — ప్రతి ఒక్కదానికీ డౌన్‌లోడ్ "
            "చేసుకోగల ఇన్వాయిస్‌తో:\n\n{url}\n\n"
            "_ఈ లింక్ మీ కోసమే, గంటలో పని చేయడం ఆగిపోతుంది. కొత్తది కావాలంటే "
            "ఎప్పుడైనా *{orders}* నొక్కండి._"
        ),
        "shortcut_section": "ఇప్పుడు ప్రసిద్ధం",
        "shortcut_body": "ఇంకేదైనా? ఒకటి ఎంచుకోండి, అదే చోట వెతుకుతాను.",
        "shortcut_button": "ఇతర ఎంపికలు",
        "owner": (
            "మీరు రెస్టారెంట్ నడుపుతున్నారా? 🍳 మాకు సంతోషం. ఇక్కడ సైన్ అప్ "
            "చేయండి, అదే రోజు నుంచి WhatsApp లో ఆర్డర్లు తీసుకోవచ్చు:\n\n{url}"
        ),
        "voice_unclear": (
            "నాకు స్పష్టంగా వినిపించలేదు. మళ్లీ చెప్పండి, లేదా ఏం తినాలని "
            "ఉందో టైప్ చేయండి."
        ),
        "voice_too_long": (
            "ఆ నోట్ కొంచెం పెద్దది — {seconds} సెకన్ల లోపు మళ్లీ పంపండి, లేదా "
            "టైప్ చేయండి."
        ),
        "voice_unavailable": (
            "అది వినలేకపోయాను. ఏం తినాలని ఉందో టైప్ చేయండి, వెతికి పెడతాను."
        ),
        "r_biryani": "బిర్యానీ",
        "r_dosa": "దోస & ఇడ్లీ",
        "r_pizza": "పిజ్జా",
        "r_burger": "బర్గర్",
        "r_chinese": "చైనీస్",
        "r_thali": "భోజనం",
        "r_dessert": "స్వీట్లు",
        "r_veg": "శాకాహారం",
    },
    "hi-en": {
        "greeting": (
            "Namaste 👋 main NOKVO Dine hoon.\n\n"
            "Batao kya khaane ka mann hai — *biryani*, *dosa*, *kuch spicy* — "
            "ya pooch lo aapke paas kya acha hai. Aasan lage to voice note "
            "bhi bhej sakte ho.\n\n"
            "Aaj kya khaana hai?"
        ),
        "nearby_button": "Mere paas",
        "discover_button": "Jagah dhoondo",
        "orders_button": "Mere orders",
        "ask_location": (
            "Apni location bhejo aur main bataata hoon aapke aas paas kya acha "
            "hai — kya banate hain, kitni door hain, aur abhi kaun khula hai."
        ),
        "ask_location_for": (
            "*{terms}* — badhiya. Apni location bhejo aur main dhoondta hoon "
            "ki aapke paas ise sabse acha kaun banata hai."
        ),
        "picks_terms": "Aapse {radius:g} km ke andar sabse achi *{terms}*:",
        "picks_plain": "Aapse {radius:g} km ke andar yeh acha hai:",
        "picks_tail": (
            "\n\nKisi pe bhi tap karo, unka WhatsApp khul jayega — message "
            "pehle se likha hai, aapko bas bhejna hai."
        ),
        "nothing_nearby": (
            "Aapse {radius:g} km ke andar abhi kuch nahi hai — hum aapke ilaake "
            "mein kitchens jod rahe hain.\n\nKoi dusri dish try karo, ya "
            "*{orders}* pe tap karke wahi mangwao jo aapko pehle se pasand hai."
        ),
        "discover_body": (
            "Aapke paas kya pak raha hai 👇\n\n{url}\n\n"
            "Jo pasand aaye us pe tap karo, main aapko unke WhatsApp pe pahucha "
            "doonga — message pehle se likha hoga, aapko bas bhejna hai."
        ),
        "orders_body": (
            "Aapke saare orders, naye pehle — har ek ke saath invoice jo aap "
            "download kar sakte ho:\n\n{url}\n\n"
            "_Yeh link sirf aapke liye hai aur ek ghante mein band ho jayega. "
            "Naya chahiye to kabhi bhi *{orders}* pe tap karo._"
        ),
        "shortcut_section": "Abhi popular",
        "shortcut_body": "Kuch aur? Ek chuno, main usi jagah pe dhoondta hoon.",
        "shortcut_button": "Aur options",
        "owner": (
            "Aap restaurant chalate ho? 🍳 Humein khushi hogi. Yahan sign up "
            "karo aur usi din se WhatsApp pe orders lena shuru karo:\n\n{url}"
        ),
        "voice_unclear": (
            "Mujhe theek se sunai nahi diya. Phir se bolo, ya type kar do kya "
            "khaane ka mann hai."
        ),
        "voice_too_long": (
            "Woh note thoda lamba tha — {seconds} second se kam mein phir bhejo, "
            "ya type kar do."
        ),
        "voice_unavailable": (
            "Main use sun nahi paaya. Type kar do kya khaane ka mann hai, main "
            "dhoond deta hoon."
        ),
        "r_biryani": "Biryani",
        "r_dosa": "Dosa & idli",
        "r_pizza": "Pizza",
        "r_burger": "Burger",
        "r_chinese": "Chinese",
        "r_thali": "Thali",
        "r_dessert": "Mithai",
        "r_veg": "Veg",
    },
    "te-en": {
        "greeting": (
            "Namaskaram 👋 nenu NOKVO Dine.\n\n"
            "Meeku em tinalani undo cheppandi — *biryani*, *dosa*, *karanga "
            "edaina* — leda mee daggara em baguntundo adagandi. Suluvuga unte "
            "voice note kuda pampavachu.\n\n"
            "Eroju em tinalani undi?"
        ),
        "nearby_button": "Naa daggara",
        "discover_button": "Chotu vetakandi",
        "orders_button": "Naa orders",
        "ask_location": (
            "Mee location pampandi, mee chuttupakkala em baguntundo cheptanu — "
            "em vanduthaaru, entha dooram, ippudu evaru terichi unnaru."
        ),
        "ask_location_for": (
            "*{terms}* — manchi enpika. Mee location pampandi, mee daggara "
            "danni baaga chesedi evaro vetiki pedtanu."
        ),
        "picks_terms": "Meeku {radius:g} km lopala uttama *{terms}*:",
        "picks_plain": "Meeku {radius:g} km lopala ivi baguntayi:",
        "picks_tail": (
            "\n\nEdaina okati nokkandi, vaari WhatsApp teruchukuntundi — message "
            "munde raasi untundi, meeru pampithe chalu."
        ),
        "nothing_nearby": (
            "Meeku {radius:g} km lopala ippatiki emi ledu — mee prantamlo "
            "kitchens cherustunnam.\n\nVere vantakam prayatninchandi, leda "
            "*{orders}* nokki meeku ishtamainadi malli order cheyandi."
        ),
        "discover_body": (
            "Mee daggara em vanduthunnaro chudandi 👇\n\n{url}\n\n"
            "Nachinadi nokkandi, vaari WhatsApp ki teesukeltanu — message munde "
            "raasi untundi, meeru pampithe chalu."
        ),
        "orders_body": (
            "Mee orders anni, kothavi munde — prati okkadaniki download "
            "chesukogala invoice tho:\n\n{url}\n\n"
            "_Ee link mee kosame, gantalo pani cheyadam agipothundi. Kothadi "
            "kavalante eppudaina *{orders}* nokkandi._"
        ),
        "shortcut_section": "Ippudu popular",
        "shortcut_body": "Inkedaina? Okati enchukondi, ade chota vetukutanu.",
        "shortcut_button": "Itara options",
        "owner": (
            "Meeru restaurant nadupuethunnara? 🍳 Maaku santosham. Ikkada sign "
            "up cheyandi, ade roju nunchi WhatsApp lo orders "
            "teesukovachu:\n\n{url}"
        ),
        "voice_unclear": (
            "Naaku spashtanga vinipinchaledu. Malli cheppandi, leda em tinalani "
            "undo type cheyandi."
        ),
        "voice_too_long": (
            "Aa note konchem peddadi — {seconds} sekanla lopu malli pampandi, "
            "leda type cheyandi."
        ),
        "voice_unavailable": (
            "Adi vinalekapoyanu. Em tinalani undo type cheyandi, vetiki pedtanu."
        ),
        "r_biryani": "Biryani",
        "r_dosa": "Dosa & idli",
        "r_pizza": "Pizza",
        "r_burger": "Burger",
        "r_chinese": "Chinese",
        "r_thali": "Bhojanam",
        "r_dessert": "Sweets",
        "r_veg": "Veg",
    },
}


def s(key: str, language: str | None = None) -> str:
    """One string, in the diner's register, falling back to English.

    ⚠️ FALLS BACK PER KEY, NOT PER LANGUAGE. A register missing one string
    should lose that sentence to English rather than lose the whole
    conversation — and `_assert_complete` means it cannot happen at all, so
    this is the belt under the braces.
    """
    table = _STRINGS.get(language or DEFAULT_LANGUAGE)
    if table is None:
        table = _STRINGS[DEFAULT_LANGUAGE]
    return table.get(key) or _STRINGS[DEFAULT_LANGUAGE][key]


# ------------------------------------------------ the English names, kept
#
# ⚠️ THESE STAY, AND NOT ONLY FOR COMPATIBILITY. `links.py` and the history
# page render outside any conversation — there is no detected language at the
# point a token expires — so English is not a fallback there, it is the answer.

GREETING = _STRINGS["en"]["greeting"]
NEARBY_BUTTON = _STRINGS["en"]["nearby_button"]
DISCOVER_BUTTON = _STRINGS["en"]["discover_button"]
ORDERS_BUTTON = _STRINGS["en"]["orders_button"]
ASK_LOCATION = _STRINGS["en"]["ask_location"]
SHORTCUT_SECTION = _STRINGS["en"]["shortcut_section"]
SHORTCUT_BODY = _STRINGS["en"]["shortcut_body"]
SHORTCUT_BUTTON = _STRINGS["en"]["shortcut_button"]

#: What the history page says when a token has run out. Kept here beside the
#: sentence that promised the hour, so the two cannot drift apart.
EXPIRED_PAGE = (
    "This link has expired. Message NOKVO Dine on WhatsApp and tap "
    f"“{ORDERS_BUTTON}” for a fresh one."
)


# ----------------------------------------------------------------- the bodies

def greeting(language: str | None = None) -> str:
    return s("greeting", language)


def nearby_button(language: str | None = None) -> str:
    return s("nearby_button", language)


def discover_button(language: str | None = None) -> str:
    return s("discover_button", language)


def orders_button(language: str | None = None) -> str:
    return s("orders_button", language)


def ask_location(language: str | None = None) -> str:
    return s("ask_location", language)


def discover_body(url: str, language: str | None = None) -> str:
    """The reply to "Find a place"."""
    return s("discover_body", language).format(url=url)


def orders_body(url: str, language: str | None = None) -> str:
    """The reply to "My orders".

    ⚠️ THE EXPIRY IS SAID OUT LOUD. The link opens every order this number has
    ever placed, so a diner deserves to know it is not a bookmark — and being
    told beforehand is the difference between "it expired, tap the button
    again" and "the link is broken".
    """
    return s("orders_body", language).format(
        url=url, orders=orders_button(language)
    )


def owner_body(url: str, language: str | None = None) -> str:
    """For somebody who turned out to be a restaurant, not a diner.

    ⚠️ A NEW BRANCH, AND IT EXISTS BECAUSE THE OLD BOT ANSWERED THESE WITH THE
    GREETING. "Do you list restaurants? I have a cloud kitchen in Kondapur" is
    a lead, and the front door was replying to it with "what are you hungry
    for?" — which is the worst possible answer, since README §1 records that
    onboarding throughput is not the constraint and sales is.
    """
    return s("owner", language).format(url=url)


def ask_location_for(terms: str, language: str | None = None) -> str:
    """The same request, when we already know what they're hungry for.

    ⚠️ THE CRAVING IS STILL ECHOED BACK, AND NOW IT IS ALSO REMEMBERED.
    `recommend.py` explained why the echo mattered when nothing was stored: the
    pin arrives in a message of its own, so saying "looking for biryani" was
    the only record that survived, and it was the diner's. Since 2026-09-22
    `app/platform_bot/memory.py` holds the craving too — but the echo stays,
    because a diner whose Redis lookup missed should still be able to see what
    was lost and say it again.
    """
    if not terms:
        return ask_location(language)
    return s("ask_location_for", language).format(terms=terms)


def picks_body(
    terms: str,
    radius_km: float,
    lines: list[str],
    language: str | None = None,
    opening: str = "",
) -> str:
    """The kitchens themselves.

    ⚠️ THE RADIUS IS STATED, NOT IMPLIED. `app/discovery/market.py` refuses to
    call anything outside it a recommendation; a diner told "near you" cannot
    check that claim, and one told "within 5 km" can.

    `opening` is the model's answer to what was actually asked, when there was
    a question to answer — see `app/platform_bot/understand.py:narrate`. It
    REPLACES the heading rather than being added above it, because two openings
    is two sentences saying the same thing, and the static one is the weaker of
    the pair by construction: it knows the radius and nothing else.
    """
    if not opening:
        opening = (
            s("picks_terms", language).format(terms=terms, radius=radius_km)
            if terms
            else s("picks_plain", language).format(radius=radius_km)
        )
    return opening + "\n\n" + "\n\n".join(lines) + s("picks_tail", language)


def nothing_nearby(
    radius_km: float, language: str | None = None, opening: str = ""
) -> str:
    """When the radius came back empty.

    ⚠️ IT SAYS WHY, AND IT DOES NOT WIDEN THE RADIUS TO SAVE FACE. A kitchen
    20 km away dressed up as a local pick is the exact thing the radius rule
    exists to stop, and "nothing yet" is a sentence a diner can act on — by
    waiting, or by ordering from somewhere they already know.
    """
    if opening:
        return opening
    return s("nothing_nearby", language).format(
        radius=radius_km, orders=orders_button(language)
    )


def voice_refusal(reason: str, seconds: int, language: str | None = None) -> str:
    """Why a voice note could not be used, in the register it was sent in.

    ⚠️ DIFFERENT FROM `app/chat/voice.py:refusal`, AND NOT A DUPLICATE OF IT.
    That one ends every sentence with "nothing was added", because on a
    restaurant's number a voice note is an ORDER and a diner who has just
    spoken one needs to know the cart is unchanged — silence on that point is
    what makes someone send it twice and order twice. This number has no cart
    to reassure anybody about; the useful thing to say instead is what to do
    next, so the wording is its own.

    ⚠️ AND THE LANGUAGE COMES FROM THE MESSAGE, NOT FROM A SETTING. The
    restaurant path keys on `Restaurant.voice_language` because by the time a
    transcript has failed there is nothing left to detect a language from. Here
    there is no restaurant to ask, so this is keyed on the register of whatever
    the diner last TYPED — remembered for exactly as long as the pin is, and
    English when there is nothing.
    """
    key = {
        "too_long": "voice_too_long",
        "too_large": "voice_too_long",
        "unclear_audio": "voice_unclear",
    }.get(reason, "voice_unavailable")
    return s(key, language).format(seconds=seconds)


def shortcuts(language: str | None = None) -> tuple[tuple[str, str], ...]:
    """The follow-up list. Each row's id carries the diner's pin (see
    `recommend.encode`), so tapping one asks a new question without asking for
    their location a second time.

    ⚠️ TEN ROWS IS THE HARD CAP across all sections and these are eight, leaving
    room for two without a payload that Meta rejects whole.

    ⚠️ THE TERM IS ALWAYS LATIN AND THE TITLE IS NEVER. The first element is
    fed to `app/discovery/query.parse` and matched against menu text, so it has
    to be a word that parser can read and a menu can hold — which after
    2026-09-22 explicitly excludes Indic script, since `query._searchable`
    now drops it. The second is what the diner reads. Translating the term
    along with the title is the mistake this split exists to prevent: it would
    have made the Telugu list search for Telugu words and find nothing, which
    is the exact bug being fixed elsewhere in this change.
    """
    return (
        ("biryani", s("r_biryani", language)),
        ("dosa", s("r_dosa", language)),
        ("pizza", s("r_pizza", language)),
        ("burger", s("r_burger", language)),
        ("chinese", s("r_chinese", language)),
        ("thali", s("r_thali", language)),
        ("dessert", s("r_dessert", language)),
        ("vegetarian", s("r_veg", language)),
    )


#: The English list, kept for the callers that have no conversation to read a
#: language from.
SHORTCUTS: tuple[tuple[str, str], ...] = shortcuts("en")


# ---------------------------------------------------------------- the asserts
#
# ⚠️ AT IMPORT, BECAUSE A TRUNCATED BUTTON HAS NO OTHER SYMPTOM. Meta truncates
# silently — `whatsapp_api.py` records it — so the alternative to failing here
# is a diner in Hyderabad reading half a word and nobody ever finding out. The
# same argument `app/router/classifiers/llm.py` makes for asserting its intent
# definitions complete at import: a missing one should break the build, not the
# product.

_LIMITS = {
    "nearby_button": 20,
    "discover_button": 20,
    "orders_button": 20,
    "shortcut_button": 20,
    "shortcut_section": 24,
    "r_biryani": 24,
    "r_dosa": 24,
    "r_pizza": 24,
    "r_burger": 24,
    "r_chinese": 24,
    "r_thali": 24,
    "r_dessert": 24,
    "r_veg": 24,
}


def _assert_complete() -> None:
    expected = set(_STRINGS[DEFAULT_LANGUAGE])
    for register, table in _STRINGS.items():
        missing = expected - set(table)
        if missing:
            raise AssertionError(
                f"copy register {register!r} is missing {sorted(missing)}"
            )
        for key, limit in _LIMITS.items():
            value = table[key]
            if len(value) > limit:
                raise AssertionError(
                    f"copy[{register!r}][{key!r}] is {len(value)} characters, "
                    f"over Meta's {limit}: {value!r}"
                )


_assert_complete()
