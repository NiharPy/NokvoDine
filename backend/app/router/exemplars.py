"""Labelled utterances, one list per intent.

These are the embedding tier's entire knowledge. Recall lives or dies here, so
each intent carries phrasings across English, Hindi (Devanagari), Telugu
(Telugu script), Hinglish and Tenglish — the same intent in six languages must
land on the same neighbourhood in vector space.

Guidelines when adding:
  - Vary the *phrasing*, not just the noun. "biryani price" and "dosa price"
    teach nothing new; "how much is X" vs "X kitne ka hai" do.
  - Keep exemplars short and single-intent. Multi-intent messages are the LLM
    tier's job; putting them here blurs the centroids.
  - Misspellings and slang belong here — they are what real diners type.
"""

from __future__ import annotations

from app.router.taxonomy import Intent

EXEMPLARS: dict[Intent, list[str]] = {
    # ------------------------------------------------------------ simple
    Intent.greeting: [
        "hi", "hello", "hey there", "good morning", "yo",
        "namaste", "नमस्ते", "हाय",
        "నమస్కారం", "హాయ్",
        "hii bhai", "hlo", "hey anna",
    ],
    Intent.restaurant_hours: [
        "kitne baje tak khula hai", "kab tak open ho", "band kab hote ho",
        "ఎన్ని గంటల వరకు ఓపెన్", "ఎప్పుడు మూసేస్తారు", "టైమింగ్స్ ఏంటి",
        "timings kya hai", "open hours cheppandi",
        "what time do you open", "are you open now", "closing time?",
        "when do you close today",
        "आप कितने बजे खुलते हैं", "अभी खुला है क्या",
        "మీరు ఎన్ని గంటలకు తెరుస్తారు", "ఇప్పుడు ఓపెన్ అయ్యిందా",
        "kitne baje band karte ho", "timing kya hai",
        "ippudu open ah", "enni gantalaki close chestaru",
    ],
    Intent.restaurant_location: [
        "where is your outlet", "which area are you in", "your shop location",
        "aapka address bhejiye", "kahan pe ho aap", "outlet kidhar hai",
        "మీ ఔట్లెట్ ఎక్కడ", "ఏ ఏరియాలో ఉన్నారు",
        "where are you located", "what's your address", "how far are you from me",
        "do you deliver to Banjara Hills",
        "आपका पता क्या है", "आप कहाँ हैं",
        "మీ అడ్రస్ ఏంటి", "మీరు ఎక్కడ ఉన్నారు",
        "address bhejo", "location kahan hai",
        "meeru ekkada unnaru", "address cheppandi",
    ],
    Intent.menu_lookup: [
        "show me the menu", "what do you have", "send menu",
        "what's on the menu today", "list your starters",
        "मेन्यू दिखाओ", "क्या क्या है आपके पास",
        "మెనూ చూపించండి", "మీ దగ్గర ఏమేమి ఉన్నాయి",
        "menu bhejo", "menu dikhao na",
        "menu chupinchandi", "meeku emi unnayi",
    ],
    Intent.item_price: [
        "how much is the paneer tikka", "price of butter chicken",
        "what does a biryani cost", "rate of garlic naan",
        "पनीर टिक्का कितने का है", "बिरयानी का दाम क्या है",
        "బిర్యానీ ధర ఎంత", "పనీర్ టిక్కా ఎంత",
        "biryani ka price kya hai", "kitne ka hai dal makhani",
        "biryani entha", "chicken 65 rate enta",
        "hw much is naan",
    ],
    Intent.item_availability: [
        "do you have gulab jamun", "is butter chicken available",
        "is the biryani in stock", "have you got any desserts left",
        "क्या गुलाब जामुन है", "बटर चिकन मिलेगा क्या",
        "గులాబ్ జామూన్ ఉందా", "బటర్ చికెన్ దొరుకుతుందా",
        "biryani available hai kya", "paneer hai abhi",
        "biryani undha", "gulab jamun unnaya",
    ],
    Intent.ingredient_question: [
        "isme pyaaz hai kya", "kya kya dala hai isme", "ismein lehsun hai",
        "దీంట్లో ఉల్లి వేశారా", "ఏమేమి వేస్తారు",
        "what goes into the dal makhani", "what is it made of",
        "what's in the paneer butter masala", "which ingredients are in dal makhani",
        "does the biryani have onion", "is there garlic in this",
        "इसमें क्या क्या पड़ता है", "दाल मखनी में क्या है",
        "దీంట్లో ఏమి ఉంటాయి", "బిర్యానీలో ఉల్లిపాయ ఉందా",
        "isme kya kya hota hai", "ingredients batao",
        "deentlo emi untayi", "ingredients cheppandi",
    ],
    Intent.allergen_question: [
        "నాకు నట్స్ అలర్జీ ఇది సేఫ్ నా", "పల్లీలు వాడతారా", "పాల పదార్థాలు ఉన్నాయా",
        "mujhe allergy hai isme nuts to nahi", "dairy free hai kya",
        "any allergens in this", "is it nut free",
        "does this contain nuts", "is there dairy in the phirni",
        "I'm allergic to peanuts, is this safe", "gluten free hai?",
        "क्या इसमें मूंगफली है", "इसमें दूध है क्या",
        "దీంట్లో పల్లీలు ఉన్నాయా", "పాలు ఉన్నాయా దీంట్లో",
        "nuts allergy hai mujhe ye safe hai",
        "naaku nuts allergy, idi safe na",
    ],
    Intent.dietary_question: [
        "is this pure veg", "veg or non veg", "purely vegetarian hai na",
        "ఇది పూర్తిగా వెజ్ ఆ", "వెజ్ నాన్ వెజ్",
        "is this vegetarian", "is the dal vegan", "is this jain food",
        "is it halal", "eggless hai kya",
        "क्या ये शाकाहारी है", "ये वेज है या नॉन वेज",
        "ఇది శాఖాహారమా", "ఇది వెజ్ ఆ నాన్ వెజ్ ఆ",
        "ye veg hai kya", "pure veg hai na",
        "idi veg na", "veg ah kada",
    ],
    Intent.order_status: [
        "na order ekkada undi", "order track cheyyandi",
        "order kahan tak pahuncha", "delivery kab tak",
        "where is my order", "has my food been dispatched",
        "how long until my order arrives", "track my order",
        "मेरा ऑर्डर कहाँ है", "खाना कब आएगा",
        "నా ఆర్డర్ ఎక్కడ ఉంది", "ఫుడ్ ఎప్పుడు వస్తుంది",
        "mera order kahan hai", "kitni der lagegi",
        "na order ekkada undi", "entha sepu padutundi",
    ],
    Intent.simple_cart_add: [
        "एक नान जोड़ दो", "दो प्लेट भेज दो", "इसे कार्ट में डालो",
        "ఇది కార్ట్ లో వేయండి", "ఒకటి యాడ్ చెయ్యండి",
        "add two chicken biryanis", "add one paneer tikka to my cart",
        "I'll take a garlic naan", "put 3 gulab jamun in",
        "दो बिरयानी जोड़ो", "एक पनीर टिक्का डाल दो",
        "రెండు చికెన్ బిర్యానీ యాడ్ చెయ్యి", "ఒక పనీర్ టిక్కా వేయండి",
        "do biryani add karo", "ek naan bhi daal do",
        "rendu chicken biryani add cheyyi", "oka biryani add cheyandi",
        "add 2 biriyani",
    ],
    Intent.simple_cart_remove: [
        "remove the naan", "take the biryani out of my cart",
        "delete gulab jamun", "cancel the paneer tikka from cart",
        "नान हटा दो", "बिरयानी निकाल दो",
        "నాన్ తీసేయండి", "బిర్యానీ తొలగించు",
        "naan hata do cart se", "biryani remove karo",
        "naan teisey", "biryani remove cheyyi",
    ],
    Intent.simple_cart_update: [
        "make it three instead of two", "change the quantity to 4",
        "I want two of those not one", "update biryani to 2",
        "इसे तीन कर दो", "मात्रा बदल दो",
        "దాన్ని మూడు చెయ్యి", "క్వాంటిటీ మార్చండి",
        "quantity badal do 3 kar do",
        "danni moodu cheyyi", "quantity change cheyyandi",
    ],
    Intent.simple_confirmation: [
        "haan theek hai", "haan bhai confirm", "ok kar do",
        "సరే కన్ఫర్మ్ చెయ్యండి", "అవును సరే",
        "yes", "yeah that's right", "confirm the order", "go ahead", "ok place it",
        "हाँ", "ठीक है", "हाँ कर दो",
        "అవును", "సరే", "ఓకే చెయ్యి",
        "haan bhai kar do", "ok confirm karo",
        "avunu cheyyandi", "sare ok",
    ],
    Intent.simple_cancellation_request: [
        "cancel my order", "I don't want it anymore", "cancel everything",
        "scrap the order",
        "मेरा ऑर्डर रद्द करो", "नहीं चाहिए अब",
        "నా ఆర్డర్ రద్దు చెయ్యి", "ఇప్పుడు వద్దు",
        "order cancel kar do", "rehne do cancel",
        "order cancel cheyyandi", "vaddu ippudu",
    ],
    # ------------------------------------------------------------ normal
    Intent.general_food_recommendation: [
        "what should I eat", "suggest something good", "I'm hungry, what's nice",
        "surprise me", "what do you recommend",
        "क्या खाऊं", "कुछ अच्छा बताओ", "आप क्या सुझाएंगे",
        "ఏమి తినాలి", "ఏదైనా మంచిది చెప్పండి",
        "kuch acha suggest karo", "kya khaun samajh nahi aa raha",
        "emaina manchidi suggest cheyyi", "naaku spicy kakunda something suggest cheyyi",
    ],
    Intent.dish_recommendation: [
        "which biryani is best here", "what's your best starter",
        "recommend a good paneer dish", "which naan should I get",
        "सबसे अच्छी बिरयानी कौन सी है", "कौन सा स्टार्टर अच्छा है",
        "ఏ బిర్యానీ బాగుంటుంది", "మంచి స్టార్టర్ ఏది",
        "konsi biryani sabse acchi hai",
        "ye biryani lo edi best",
    ],
    Intent.cuisine_recommendation: [
        "I feel like Chinese tonight", "suggest something south indian",
        "what mughlai do you have that's good", "in the mood for street food",
        "आज चाइनीज खाने का मन है", "साउथ इंडियन कुछ बताओ",
        "ఈరోజు చైనీస్ తినాలని ఉంది", "సౌత్ ఇండియన్ ఏదైనా చెప్పండి",
        "aaj chinese khane ka mann hai",
        "eerooju chinese thinali anipistundi",
    ],
    Intent.personalized_recommendation: [
        "what would I like based on my taste", "suggest something for me",
        "you know what I like, pick something", "something I'd enjoy",
        "मेरे टेस्ट के हिसाब से कुछ बताओ",
        "నా టేస్ట్ ప్రకారం ఏదైనా చెప్పండి",
        "mere hisaab se kuch suggest karo",
        "naa taste ki tagattu emaina cheppandi",
    ],
    Intent.reorder_request: [
        "order the same as last time", "repeat my last order",
        "get me my usual", "same as always",
        "पिछली बार वाला फिर से", "वही दोबारा भेज दो",
        "గత సారి లాగే ఆర్డర్ చెయ్యి", "మామూలుది పంపండి",
        "pichli baar wala hi order kar do",
        "gatha sari laage cheyyi",
    ],
    Intent.multi_item_order: [
        "two biryanis, a naan and a gulab jamun",
        "I want paneer tikka, dal makhani and two rotis",
        "get me 2 butter chicken and 3 naan",
        "दो बिरयानी एक नान और एक मिठाई",
        "రెండు బిర్యానీ ఒక నాన్ ఒక స్వీట్",
        "do biryani ek naan aur ek sweet bhej do",
        "rendu biryani oka naan oka sweet",
    ],
    Intent.multi_constraint_recommendation: [
        "something for 4 people, one vegetarian, under 1500",
        "find me a veg dish that isn't spicy and is under 300",
        "dinner for three, no onion garlic, budget 1000",
        "चार लोगों के लिए कुछ, एक वेज, 1500 के अंदर",
        "నలుగురికి ఏదైనా, ఒకరు వెజ్, 1500 లోపు",
        "4 logon ke liye kuch veg aur non veg dono 1500 ke andar",
        "naluguriki emaina, okaru veg, 1500 lopu",
    ],
    Intent.restaurant_comparison: [
        "which restaurant is better for biryani",
        "compare these two places", "who has better reviews",
        "कौन सा रेस्टोरेंट बेहतर है", "इन दोनों में क्या फर्क है",
        "ఏ రెస్టారెంట్ మంచిది", "ఈ రెండింటిలో తేడా ఏంటి",
        "konsa restaurant better hai biryani ke liye",
        "ee rendu lo edi better",
    ],
    Intent.menu_comparison: [
        "what's the difference between the two biryanis",
        "paneer tikka or chilli mushroom, which is better",
        "compare butter chicken and chicken 65",
        "इन दोनों डिश में क्या फर्क है",
        "ఈ రెండు వంటకాల మధ్య తేడా ఏంటి",
        "dono me kya farak hai",
        "ee rendintiki teda enti",
    ],
    Intent.previous_order_reference: [
        "what did I order last time", "show my past orders",
        "what was in my order yesterday", "my order history",
        "पिछली बार क्या मंगाया था", "मेरे पुराने ऑर्डर दिखाओ",
        "గత సారి ఏమి ఆర్డర్ చేశాను", "నా పాత ఆర్డర్లు చూపించు",
        "pichli baar kya order kiya tha",
        "gatha sari emi order chesanu",
    ],
    Intent.order_modification: [
        "make the biryani less spicy", "no onions in my order please",
        "change my delivery address", "add extra raita to that",
        "बिरयानी कम तीखी बनाना", "प्याज मत डालना",
        "బిర్యానీ తక్కువ కారంగా చెయ్యండి", "ఉల్లిపాయ వేయవద్దు",
        "biryani thoda kam teekha banana",
        "biryani takkuva karam ga cheyyandi",
    ],
    Intent.general_restaurant_question: [
        "do you do party orders", "is there parking",
        "do you take cash on delivery", "can I book a table",
        "क्या आप पार्टी ऑर्डर लेते हैं", "कैश ऑन डिलीवरी है क्या",
        "మీరు పార్టీ ఆర్డర్లు తీసుకుంటారా", "క్యాష్ ఆన్ డెలివరీ ఉందా",
        "cod available hai kya",
        "cash on delivery undha",
    ],
    Intent.customer_preference_based_request: [
        "I don't eat spicy food, keep that in mind",
        "remember I'm vegetarian", "I prefer less oil in everything",
        "मुझे तीखा नहीं चाहिए याद रखना",
        "నేను కారం తినను గుర్తు పెట్టుకోండి",
        "mujhe teekha nahi chahiye yaad rakhna",
        "naaku karam padadu gurthu pettukondi",
    ],
    # ----------------------------------------------------------- complex
    Intent.complex_personalized_recommendation: [
        "I'm bored of everything I've ordered before, look at my history and "
        "suggest something completely different I'd probably enjoy",
        "based on what I usually order, find me something new but still my style",
        "analyse my taste and recommend something I've never tried",
        "मैंने जो पहले मंगाया है उससे अलग कुछ ढूंढो जो मुझे पसंद आए",
        "నేను ఇంతకు ముందు ఆర్డర్ చేసిన వాటికి భిన్నంగా నాకు నచ్చేది ఏదైనా చెప్పండి",
        "ab tak jo khaya usse bilkul alag kuch dhoondo jo mujhe pasand aaye",
    ],
    Intent.multi_restaurant_discovery: [
        "find the best shawarma around me, compare the top options, consider my "
        "previous orders and recommend the one I'd most likely enjoy",
        "search nearby restaurants for good biryani, compare them and pick one for me",
        "which place near me should I order from tonight and why",
        "मेरे आसपास सबसे अच्छा शवरमा ढूंढो, तुलना करो और बताओ कौन सा लूं",
        "నా దగ్గర ఉన్న బెస్ట్ షవర్మా వెతికి పోల్చి ఏది తీసుకోవాలో చెప్పండి",
        "aas paas ke best biryani places dhoondh ke compare karke batao",
    ],
    Intent.complex_multi_constraint_search: [
        "find dinner for 6, two vegans, one nut allergy, nothing spicy, "
        "under 3000, delivered before 9pm",
        "I need food for a party of 10 with jain and non veg options within budget",
        "something gluten free, high protein, under 400 calories and under 500 rupees",
        "छह लोगों के लिए खाना चाहिए, दो वीगन, एक को नट्स से एलर्जी, 3000 के अंदर",
        "ఆరుగురికి డిన్నర్ కావాలి, ఇద్దరు వీగన్, ఒకరికి నట్స్ అలర్జీ, 3000 లోపు",
    ],
    Intent.complex_previous_order_analysis: [
        "how much have I spent on food this month and what's my most ordered dish",
        "analyse my ordering patterns over the last three months",
        "am I ordering more non veg than veg lately",
        "इस महीने मैंने कितना खर्च किया और सबसे ज्यादा क्या मंगाया",
        "ఈ నెలలో నేను ఎంత ఖర్చు చేశాను, ఎక్కువగా ఏమి ఆర్డర్ చేశాను",
    ],
    Intent.ambiguous_multi_intent_request: [
        "show me the best biryani under 500, add two to my cart and tell me "
        "which one I ordered last time",
        "what's good, also cancel my last order and tell me your timings",
        "recommend something, add it, and check if my previous order was delivered",
        "कुछ अच्छा बताओ, कार्ट में डालो और पिछला ऑर्डर भी बताओ",
    ],
    Intent.complex_reasoning_request: [
        "if I order the thali is it cheaper than ordering the items separately",
        "work out the best value combination for two people under 800",
        "which combo gives me the most protein for my money",
        "अगर मैं थाली लूं तो अलग अलग लेने से सस्ता पड़ेगा क्या",
        "థాలీ తీసుకుంటే విడిగా తీసుకోవడం కంటే చౌకగా ఉంటుందా",
    ],
    Intent.complex_planning_request: [
        "plan a week of dinners for me that stays under 5000 and isn't repetitive",
        "help me plan a birthday dinner for 12 people with a mix of cuisines",
        "build me a meal plan for the next three days based on what I like",
        "पूरे हफ्ते का डिनर प्लान बनाओ 5000 के अंदर",
        "వారం మొత్తం డిన్నర్ ప్లాన్ చెయ్యండి 5000 లోపు",
    ],
    # `unknown` has no exemplars on purpose: it is what you get when nothing
    # else matches, so giving it a centroid would let it win by similarity.
    Intent.unknown: [],
}


def all_exemplars() -> list[tuple[str, Intent]]:
    """Flat (text, intent) pairs, in a stable order so the index is reproducible."""
    return [
        (text, intent)
        for intent in Intent
        for text in EXEMPLARS.get(intent, [])
    ]


def coverage() -> dict[Intent, int]:
    return {i: len(EXEMPLARS.get(i, [])) for i in Intent}
