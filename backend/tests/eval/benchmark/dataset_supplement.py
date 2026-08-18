"""Supplementary benchmark cases — weighted to Indic languages.

Written after a composition check showed hi/te/hi-en/te-en/mx short of target
and the complex-tier intents thin. Deliberately avoids phrasings already in
`app/router/exemplars.py`, so it grows the *unseen* portion of the benchmark.

Ground truth authored here, never derived from router output.
"""

E, H, T, HE, TE, MX = "en", "hi", "te", "hi-en", "te-en", "mx"

SUPPLEMENT_CASES: dict[str, list[tuple[str, str]]] = {
    "greeting": [
        (H, "और भाई कैसे हो"), (H, "जय श्री राम भाई"), (H, "हेलो कोई है"),
        (H, "भाई सुन रहे हो"), (H, "गुड इवनिंग"), (T, "ఏమన్నా అన్నా"),
        (T, "బాగున్నారా"), (T, "హలో ఎవరైనా ఉన్నారా"), (T, "అన్నా వింటున్నారా"),
        (T, "గుడ్ ఈవెనింగ్"), (HE, "aur bhai kaise ho"), (HE, "koi hai wahan"),
        (HE, "bhai sun rahe ho"), (HE, "good evening bhaiya"), (HE, "arre bhai hello"),
        (TE, "emanna anna"), (TE, "bagunnara"), (TE, "evaraina unnara"),
        (TE, "anna vintunnara"), (TE, "good evening anna"), (MX, "arre anna kaise ho"),
        (MX, "bhai bagunnara"),
    ],
    "restaurant_hours": [
        (H, "कितने बजे खुलेगा कल"), (H, "रात को कितने बजे तक"), (H, "लंच टाइम में खुला रहता है"),
        (H, "छुट्टी कब रहती है"), (T, "రేపు ఎన్ని గంటలకు తెరుస్తారు"), (T, "రాత్రి ఎన్ని గంటల వరకు"),
        (T, "లంచ్ టైం లో తెరిచి ఉంటుందా"), (T, "సెలవు ఎప్పుడు"), (HE, "kal kitne baje khulega"),
        (HE, "raat ko kitne baje tak khula"), (HE, "lunch time me open rehta hai"), (HE, "chutti kab hoti hai"),
        (TE, "repu enni gantalaki teruvutaru"), (TE, "ratri enni gantala varaku"), (TE, "lunch time lo teriche untunda"),
        (TE, "selavu eppudu anna"), (MX, "bhai repu kitne baje khulega"), (MX, "anna raat ko enni gantalaki"),
    ],
    "restaurant_location": [
        (H, "गाड़ी पार्क कहाँ करूं"), (H, "मेट्रो स्टेशन के पास हो"), (H, "कोंडापुर डिलीवरी करते हो"),
        (H, "गूगल मैप लिंक भेजो"), (T, "బండి ఎక్కడ పార్క్ చెయ్యాలి"), (T, "మెట్రో స్టేషన్ దగ్గరా"),
        (T, "కొండాపూర్ డెలివరీ చేస్తారా"), (T, "గూగుల్ మ్యాప్ లింక్ పంపండి"), (HE, "gaadi kahan park karu"),
        (HE, "metro station ke paas ho kya"), (HE, "kondapur delivery karte ho"), (HE, "google map link bhejo"),
        (TE, "bandi ekkada park cheyyali"), (TE, "metro station daggara na"), (TE, "kondapur delivery chestara"),
        (TE, "google map link pampandi"), (MX, "bhai kondapur delivery unda"), (MX, "anna metro ke paas ho"),
    ],
    "menu_lookup": [
        (H, "आज का स्पेशल क्या है"), (H, "थाली में क्या क्या आता है"), (H, "मिठाई में क्या क्या है"),
        (H, "कॉम्बो का मेन्यू भेजो"), (T, "ఈరోజు స్పెషల్ ఏంటి"), (T, "థాలీలో ఏమేమి వస్తాయి"),
        (T, "స్వీట్స్ లో ఏమి ఉన్నాయి"), (T, "కాంబో మెనూ పంపండి"), (HE, "aaj ka special kya hai"),
        (HE, "thali me kya kya aata hai"), (HE, "sweets me kya hai"), (HE, "combo ka menu bhejo bhai"),
        (TE, "eeroju special enti"), (TE, "thali lo emi vastayi"), (TE, "sweets lo emi unnayi"),
        (TE, "combo menu pampandi anna"), (MX, "bhai aaj ka special enti"), (MX, "anna thali me kya aata hai"),
    ],
    "item_price": [
        (H, "फैमिली पैक कितने का है"), (H, "आधा प्लेट का दाम"), (H, "जंबो साइज़ कितने का"),
        (H, "डिलीवरी चार्ज कितना है"), (T, "ఫ్యామిలీ ప్యాక్ ఎంత"), (T, "హాఫ్ ప్లేట్ ధర"),
        (T, "జంబో సైజు ఎంత"), (T, "డెలివరీ చార్జ్ ఎంత"), (HE, "family pack kitne ka hai"),
        (HE, "half plate ka rate"), (HE, "jumbo size kitne ka"), (HE, "delivery charge kitna hai"),
        (TE, "family pack entha"), (TE, "half plate rate"), (TE, "jumbo size entha"),
        (TE, "delivery charge entha anna"), (MX, "bhai family pack entha"), (MX, "anna half plate kitne ka"),
    ],
    "item_availability": [
        (H, "हैदराबादी दम बिरयानी है"), (H, "चिकन 65 बचा है क्या"), (H, "पनीर की डिश मिलेगी"),
        (H, "लस्सी है क्या"), (T, "హైదరాబాదీ దమ్ బిర్యానీ ఉందా"), (T, "చికెన్ 65 మిగిలిందా"),
        (T, "పనీర్ డిష్ దొరుకుతుందా"), (T, "లస్సీ ఉందా"), (HE, "hyderabadi dum biryani hai kya"),
        (HE, "chicken 65 bacha hai"), (HE, "paneer ki dish milegi"), (HE, "lassi hai kya bhai"),
        (TE, "hyderabadi dum biryani unda"), (TE, "chicken 65 migilinda"), (TE, "paneer dish dorukutunda"),
        (TE, "lassi unda anna"), (MX, "bhai chicken 65 unda"), (MX, "anna lassi hai kya"),
    ],
    "ingredient_question": [
        (H, "इसमें दही डालते हो"), (H, "मसाला कितना तेज़ है"), (H, "इसमें काजू है क्या"),
        (T, "దీంట్లో పెరుగు వేస్తారా"), (T, "మసాలా ఎంత ఘాటుగా ఉంటుంది"), (T, "దీంట్లో జీడిపప్పు ఉందా"),
        (HE, "isme dahi dalte ho"), (HE, "masala kitna tez hai"), (HE, "isme kaju hai kya"),
        (TE, "deentlo perugu vestara"), (TE, "masala entha ghatuga untundi"), (TE, "deentlo jeedipappu unda"),
        (MX, "bhai deentlo kaju hai"),
    ],
    "allergen_question": [
        (H, "सोया है इसमें"), (H, "सी फूड से एलर्जी है मुझे"), (T, "సోయా ఉందా దీంట్లో"),
        (T, "సీ ఫుడ్ అలర్జీ నాకు"), (HE, "soya hai isme kya"), (HE, "sea food se allergy hai mujhe"),
        (TE, "soya unda deentlo"), (TE, "sea food allergy naaku anna"), (MX, "bhai soya unda isme"),
    ],
    "dietary_question": [
        (H, "बिना लहसुन वाला कुछ है"), (H, "उपवास का खाना मिलेगा"), (T, "వెల్లుల్లి లేకుండా ఏదైనా ఉందా"),
        (T, "ఉపవాసం ఫుడ్ దొరుకుతుందా"), (HE, "bina lehsun wala kuch hai"), (HE, "vrat ka khana milega"),
        (TE, "vellulli lekunda emaina unda"), (TE, "upavasam food dorukutunda"), (MX, "bhai bina lehsun emaina unda"),
    ],
    "order_status": [
        (H, "डिलीवरी बॉय का नंबर दो"), (H, "कितनी दूर है डिलीवरी"), (H, "एक घंटा हो गया भाई"),
        (T, "డెలివరీ బాయ్ నంబర్ ఇవ్వండి"), (T, "డెలివరీ ఎంత దూరంలో ఉంది"), (T, "గంట అయ్యింది అన్నా"),
        (HE, "delivery boy ka number do"), (HE, "kitni door hai delivery"), (HE, "ek ghanta ho gaya bhai"),
        (TE, "delivery boy number ivvandi"), (TE, "delivery entha duram lo undi"), (TE, "gante ayyindi anna"),
        (MX, "bhai delivery boy number ivvandi"),
    ],
    "simple_cart_add": [
        (H, "एक लस्सी भी जोड़ दो"), (H, "दो प्लेट और चाहिए"), (H, "एक फुल बिरयानी डालो"),
        (T, "ఒక లస్సీ కూడా వేయండి"), (T, "రెండు ప్లేట్లు ఇంకా కావాలి"), (T, "ఒక ఫుల్ బిర్యానీ వేయి"),
        (HE, "ek lassi bhi add kar do"), (HE, "do plate aur chahiye"), (HE, "ek full biryani daal do"),
        (TE, "oka lassi kuda veyandi"), (TE, "rendu plates inka kavali"), (TE, "oka full biryani veyi anna"),
        (MX, "bhai oka lassi add karo"), (MX, "anna do plate kavali"),
    ],
    "simple_cart_remove": [
        (H, "कोक हटा दो भाई"), (H, "एक प्लेट कम कर दो"), (T, "కోక్ తీసేయండి అన్నా"),
        (T, "ఒక ప్లేట్ తగ్గించండి"), (HE, "coke hata do bhai"), (HE, "ek plate kam kar do"),
        (TE, "coke teiseyandi anna"), (TE, "oka plate thaggincandi"), (MX, "bhai coke teisey"),
    ],
    "simple_cart_update": [
        (H, "फुल प्लेट कर दो"), (H, "हाफ कर दो भाई"), (T, "ఫుల్ ప్లేట్ చెయ్యండి"),
        (T, "హాఫ్ చెయ్యి అన్నా"), (HE, "full plate kar do"), (HE, "half kar do bhai"),
        (TE, "full plate cheyyandi"), (TE, "half cheyyi anna"), (MX, "bhai full plate cheyyi"),
    ],
    "simple_confirmation": [
        (H, "हाँ भेज दो"), (H, "चलो ठीक है"), (T, "అవును పంపండి"),
        (T, "సరే పంపేయ్"), (HE, "haan bhej do"), (HE, "chalo theek hai"),
        (TE, "avunu pampandi"), (TE, "sare pampeyi"), (MX, "haan pampandi"),
    ],
    "simple_cancellation_request": [
        (H, "नहीं भेजना अब"), (H, "ऑर्डर रोक दो"), (T, "ఇప్పుడు పంపవద్దు"),
        (T, "ఆర్డర్ ఆపండి"), (HE, "nahi bhejna ab"), (HE, "order rok do bhai"),
        (TE, "ippudu pampakandi"), (TE, "order aapandi anna"), (MX, "bhai order aapandi"),
    ],
    "general_food_recommendation": [
        (H, "कुछ हल्का बताओ आज"), (H, "बारिश के मौसम में क्या अच्छा लगेगा"), (T, "ఈరోజు తేలికగా ఏదైనా చెప్పండి"),
        (T, "వర్షం లో ఏమి బాగుంటుంది"), (HE, "kuch halka batao aaj"), (HE, "barish me kya acha lagega"),
        (TE, "eeroju thelikaga emaina cheppu"), (TE, "varsham lo emi baguntundi"), (MX, "bhai eeroju halka kuch batao"),
    ],
    "dish_recommendation": [
        (H, "सबसे फेमस डिश कौन सी है"), (T, "మీ ఫేమస్ డిష్ ఏది"), (HE, "sabse famous dish kaunsi hai"),
        (TE, "mee famous dish edi anna"),
    ],
    "cuisine_recommendation": [
        (H, "मुझे साउथ इंडियन ब्रेकफास्ट चाहिए"), (T, "సౌత్ ఇండియన్ బ్రేక్ ఫాస్ట్ కావాలి"), (HE, "south indian breakfast chahiye"),
        (TE, "south indian breakfast kavali"),
    ],
    "personalized_recommendation": [
        (H, "मेरे लिए कुछ चुन दो जो हल्का हो"), (T, "నా కోసం తేలికగా ఏదైనా ఎంచుకోండి"), (HE, "mere liye kuch halka choose karo"),
        (TE, "naa kosam thelikaga emaina enchukondi"),
    ],
    "reorder_request": [
        (H, "वही भेज दो जो कल भेजा था"), (T, "నిన్న పంపినదే పంపండి"), (HE, "kal jo bheja tha wahi bhej do"),
        (TE, "ninna pampinade pampandi"),
    ],
    "multi_item_order": [
        (H, "चार बिरयानी दो कोक और एक स्वीट"), (T, "నాలుగు బిర్యానీ రెండు కోక్ ఒక స్వీట్"), (HE, "chaar biryani do coke aur ek sweet"),
        (TE, "nalugu biryani rendu coke oka sweet"),
    ],
    "multi_constraint_recommendation": [
        (H, "दो लोगों के लिए 500 में वेज"), (T, "రెండు మందికి 500 లో వెజ్"), (HE, "do logon ke liye 500 me veg"),
        (TE, "rendu mandiki 500 lo veg"),
    ],
    "restaurant_comparison": [
        (H, "इनमें से कौन सा बेहतर है"), (T, "వీటిలో ఏది మంచిది"), (HE, "inme se kaunsa better hai"),
        (TE, "veetilo edi manchidi"),
    ],
    "menu_comparison": [
        (H, "दोनों बिरयानी में क्या अंतर है"), (T, "రెండు బిర్యానీల మధ్య తేడా"), (HE, "dono biryani me kya antar hai"),
        (TE, "rendu biryanila madhya teda"),
    ],
    "previous_order_reference": [
        (H, "परसों क्या मंगाया था"), (T, "మొన్న ఏమి తెప్పించాను"), (HE, "parso kya mangaya tha"),
        (TE, "monna emi teppinchanu"),
    ],
    "order_modification": [
        (H, "कम नमक डालना"), (T, "తక్కువ ఉప్పు వేయండి"), (HE, "kam namak dalna"),
        (TE, "takkuva uppu veyandi"),
    ],
    "general_restaurant_question": [
        (H, "जीएसटी अलग से लगता है"), (T, "జీఎస్టీ వేరుగా వేస్తారా"), (HE, "gst alag se lagta hai kya"),
        (TE, "gst verugaa vestara"),
    ],
    "customer_preference_based_request": [
        (H, "मुझे हमेशा कम तीखा भेजना याद रखो"), (T, "నాకు ఎప్పుడూ తక్కువ కారం పంపండి గుర్తుంచుకోండి"), (HE, "mujhe hamesha kam teekha bhejna yaad rakho"),
        (TE, "naaku eppudu takkuva karam pampandi gurthunchukondi"),
    ],
    "complex_personalized_recommendation": [
        (H, "मेरे पिछले सारे ऑर्डर देखकर कुछ बिल्कुल नया बताओ जो मुझे पसंद आएगा"), (T, "నా పాత ఆర్డర్లు అన్నీ చూసి పూర్తిగా కొత్తది చెప్పండి నాకు నచ్చేది"), (HE, "mere saare purane order dekh ke kuch bilkul naya batao jo pasand aaye"),
        (TE, "naa patha orders anni chusi purtiga kothadi cheppandi naaku nachchedi"), (MX, "bhai naa patha orders dekh ke bilkul naya batao"),
    ],
    "multi_restaurant_discovery": [
        (H, "आसपास के सारे बिरयानी वाले देखो रेटिंग कंपेयर करो और एक चुनो"), (T, "చుట్టుపక్కల బిర్యానీ షాపులు అన్నీ చూసి రేటింగ్ పోల్చి ఒకటి ఎంచుకోండి"), (HE, "aas paas ke saare biryani wale dekho rating compare karo aur ek chuno"),
        (TE, "chuttupakkala biryani shops anni chusi rating polchi okati enchukondi"), (MX, "bhai aas paas ke shops dekho compare karo okati enchukondi"),
    ],
    "complex_multi_constraint_search": [
        (H, "पंद्रह लोगों के लिए दो जैन एक डायबिटिक 8000 के अंदर शाम सात बजे तक"), (T, "పదిహేను మందికి ఇద్దరు జైన్ ఒకరు డయాబెటిక్ 8000 లోపు సాయంత్రం ఏడు గంటలకి"), (HE, "15 logon ke liye do jain ek diabetic 8000 ke andar shaam 7 baje tak"),
        (TE, "padihenu mandiki iddaru jain okaru diabetic 8000 lopu sayantram edu gantalaki"), (MX, "bhai 15 mandiki do jain 8000 lopu shaam tak"),
    ],
    "complex_previous_order_analysis": [
        (H, "पिछले छह महीने में मैंने कितना खर्च किया और कौन सी डिश सबसे ज्यादा"), (T, "గత ఆరు నెలల్లో ఎంత ఖర్చు చేశాను ఏ డిష్ ఎక్కువగా"), (HE, "pichle 6 mahine me kitna kharch kiya aur kaunsi dish sabse zyada"),
        (TE, "gatha aaru nelallo entha kharchu chesanu ye dish ekkuvaga"), (MX, "bhai pichle 6 mahine me entha kharchu chesanu"),
    ],
    "complex_reasoning_request": [
        (H, "थाली और अलग अलग में से क्या फायदे का सौदा है हिसाब लगाओ"), (T, "థాలీ మరియు విడిగా తీసుకోవడంలో ఏది లాభం లెక్క చెప్పండి"), (HE, "thali aur alag alag me kya faayde ka sauda hai hisaab lagao"),
        (TE, "thali mariyu vidiga teesukovadam lo edi labham lekka cheppandi"), (MX, "bhai thali sasta ah hisaab lagao"),
    ],
    "complex_planning_request": [
        (H, "अगले पांच दिन का खाना प्लान करो रोज़ अलग और 4000 के अंदर"), (T, "వచ్చే ఐదు రోజుల ఫుడ్ ప్లాన్ చెయ్యండి రోజూ వేరుగా 4000 లోపు"), (HE, "agle 5 din ka khana plan karo roz alag aur 4000 ke andar"),
        (TE, "vachche aidu rojula food plan cheyyandi roju veruga 4000 lopu"), (MX, "bhai agle 5 din ka plan karo 4000 lopu"),
    ],
    "ambiguous_multi_intent_request": [
        (H, "खुला है कितने बजे तक और मटन है और दाम बताओ और कैंसिल भी करना है"), (T, "ఓపెన్ ఉందా ఎన్ని గంటల వరకు మటన్ ఉందా ధర చెప్పు క్యాన్సిల్ కూడా చెయ్యాలి"), (HE, "khula hai kitne baje tak aur mutton hai aur price batao aur cancel bhi karna hai"),
        (TE, "open unda enni gantala varaku mutton unda rate cheppu cancel kuda cheyyali"), (MX, "bhai khula hai mutton unda price cheppu cancel karo"),
    ],
    "unknown": [
        (H, "वो जो पिछली बार था"), (H, "आप जानते हो ना"), (H, "बाद में बताता हूं"),
        (T, "గత సారి ఉన్నది"), (T, "మీకు తెలుసు కదా"), (T, "తర్వాత చెప్తాను"),
        (HE, "wo jo pichli baar tha"), (HE, "aap jaante ho na"), (HE, "baad me batata hu"),
        (TE, "gatha sari unnadi"), (TE, "meeku telusu kada"), (TE, "tarvata cheptanu"),
        (MX, "bhai wo jo tha adi"), (MX, "anna aap jaante ho"), (E, "the thing"),
        (E, "you remember"), (E, "like usual na"), (E, "that combo thing"),
        (E, "idk"), (E, "leave it"),
    ],
}

# Deliberate multi-language code-switching inside a single message, which is
# how a lot of real Hyderabad WhatsApp traffic actually reads.
MIXED_HEAVY: list[tuple[str, str, str]] = [
    (MX, "bhai biryani entha undi price bata do", "item_price"),
    (MX, "anna do plate add karo please", "simple_cart_add"),
    (MX, "bhai order ekkada undi kitni der", "order_status"),
    (MX, "anna veg unda kya bhai", "dietary_question"),
    (MX, "bhai timings enti aur parking hai", "general_restaurant_question"),
    (MX, "anna kuch spicy vaddu suggest karo", "general_food_recommendation"),
    (MX, "bhai cancel cheyyi order nahi chahiye", "simple_cancellation_request"),
    (MX, "anna menu bhejo aur price bata do", "menu_lookup"),
    (MX, "bhai gatha sari wala hi bhej do", "reorder_request"),
    (MX, "anna 4 mandiki 1500 ke andar veg batao", "multi_constraint_recommendation"),
    (MX, "bhai address bhejo aur kitni door hai", "restaurant_location"),
    (MX, "anna sweets unda kya", "item_availability"),
    (MX, "bhai deentlo pyaaz dalte ho", "ingredient_question"),
    (MX, "anna nuts allergy hai mujhe safe na", "allergen_question"),
    (MX, "bhai naan teisey roti daal do", "simple_cart_update"),
    (MX, "anna haan theek hai pampandi", "simple_confirmation"),
    (MX, "bhai ye biryani best batao", "dish_recommendation"),
    (MX, "anna chinese khane ka mann hai kuch cheppu", "cuisine_recommendation"),
    (MX, "bhai naa taste ke hisaab se batao", "personalized_recommendation"),
    (MX, "anna rendu biryani ek naan do coke", "multi_item_order"),
    (MX, "bhai ee rendintiki farak kya hai", "menu_comparison"),
    (MX, "anna kaunsa restaurant better hai biryani ki", "restaurant_comparison"),
    (MX, "bhai ninna kya order kiya tha", "previous_order_reference"),
    (MX, "anna kam karam ga banao pyaaz mat dalna", "order_modification"),
    (MX, "bhai naaku karam padadu yaad rakhna always", "customer_preference_based_request"),
]


# Final batch: the hardest realistic cases — fragments, speech-to-text
# artefacts, repeated words, heavy misspelling. Added last to bring the total
# to exactly 1,500; trimmed deterministically by the builder if it overshoots.
HARD_EDGE: list[tuple[str, str, str]] = [
    (E, "biryani biryani chahiye", "simple_cart_add"),
    (E, "hw mch", "item_price"),
    (E, "opn now", "restaurant_hours"),
    (E, "wher r u", "restaurant_location"),
    (E, "menu menu", "menu_lookup"),
    (E, "chiken biriyani avilable", "item_availability"),
    (E, "add add one more pls", "simple_cart_add"),
    (E, "cancle it", "simple_cancellation_request"),
    (E, "veg veg only", "dietary_question"),
    (E, "ordr status pls", "order_status"),
    (E, "sugest smthng", "general_food_recommendation"),
    (E, "wat u recomend", "general_food_recommendation"),
    (E, "prise of biriyani", "item_price"),
    (E, "nut alergy", "allergen_question"),
    (E, "remov the coke", "simple_cart_remove"),
    (HE, "bhai bhai suno", "greeting"),
    (HE, "kitne ka kitne ka", "item_price"),
    (HE, "hai kya hai kya", "item_availability"),
    (HE, "jaldi bhejo bhai order", "order_status"),
    (HE, "arre yaar kuch batao na", "general_food_recommendation"),
    (HE, "plz cancel plz", "simple_cancellation_request"),
    (HE, "add kar do na yaar", "simple_cart_add"),
    (TE, "anna anna vinu", "greeting"),
    (TE, "entha entha", "item_price"),
    (TE, "unda unda", "item_availability"),
    (TE, "thoragaa pampu anna", "order_status"),
    (TE, "emaina cheppu na anna", "general_food_recommendation"),
    (TE, "cancel cheyyi anna plz", "simple_cancellation_request"),
    (TE, "add cheyyi na anna", "simple_cart_add"),
    (H, "भाई भाई सुनो", "greeting"),
    (H, "कितने का कितने का", "item_price"),
    (H, "है क्या है क्या", "item_availability"),
    (H, "जल्दी भेजो ऑर्डर", "order_status"),
    (T, "అన్నా అన్నా విను", "greeting"),
    (T, "ఎంత ఎంత", "item_price"),
    (T, "ఉందా ఉందా", "item_availability"),
    (T, "తొందరగా పంపు అన్నా", "order_status"),
    (MX, "bhai anna kuch batao na", "general_food_recommendation"),
    (MX, "anna bhai entha kitna", "item_price"),
    (MX, "bhai plz cancel cheyyi", "simple_cancellation_request"),
    (E, "you know that thing i always get", "unknown"),
    (E, "same but different", "unknown"),
    (HE, "wahi wala jo hamesha", "unknown"),
    (TE, "ade kani veru", "unknown"),
    (MX, "bhai wahi adi always", "unknown"),
]
