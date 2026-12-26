"""Does a word on this paper turn its money round, take it back, or count it twice?

A list of bad wordings never ends: the next one enters a refund as spent. So it
is the other way round. ANY word of these families makes a person look, unless
the phrase it stands in is known to be harmless. A wording nobody thought of
then costs a look, and never a wrong entry.

A phrase is harmless when it cannot be said of this paper's own money: "refunds
within 30 days" is, "your refund" is not. When in doubt, leave it out.
"""

import re

_BACK = r"(?:returns?|refunds?|exchanges?|cancell?ations?|credits?|replacements?)"
_BACKS = r"(?:returns|refunds|exchanges|cancell?ations|adjustments|disputes|rebates|claims|allowances|deductions)"
_TAKEN = r"(?:return|refund|exchang|cancel|void|credit|revers|declin|disput|adjust|redeem)\w*"
_LATE = r"(?:past[ -]?due|over ?-?due|unpaid|not (?:yet )?paid|delinquent|outstanding)"
_MANY = r"(?:accounts|balances|invoices|amounts|bills|payments|charges|premiums|fees)"
_RULED = r"(?:subject|charged|assessed|accrue|incur|bear|cost|may|will|must|shall|after|over|beyond|more than|older|by|within|on|when|\d+ days)\b"
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"

_CHARGE, _CHARGED = r"(?:charge|bill|debit|take|collect)", r"(?:charged|billed|debited|taken|collected)"

# What a business says to everybody, in the plural or with a "may": it is not about this paper.
_RULES = (
    rf"(?:no (?:\w+ )?{_BACK}|(?:all|any|without|free|easy|about|for|accept|and|or) (?:\w+ )?{_BACKS})\b(?:(?:,? (?:or|and|&) |, ?| ?/ ?)(?:no )?{_BACK}\b)*",
    rf"{_BACKS}\b[^.!$]{{0,60}}?\b(?:will|shall|are|must|may|can(?:not)?|requires?|take|only|should|within|by|accepted|subject|with (?:\w+ )?receipt)\b[^.!$]{{0,40}}",
    rf"{_BACK}(?: ?(?:/|&|and|or) ?{_BACK})* (?:polic(?:y|ies)|within|window|cent(?:er|re)|label|terms|desk|subject to|fees?|requests?)", rf"refund (?:or|and) {_BACK}",
    rf"(?:for|or|receive) (?:an? |full |partial |cash |store |in-?store )*{_BACK}\b(?! (?:receipt|issued|of))",
    rf"(?:may|can|cannot|can't|must|should|will not|not) (?:only |also |not )?be (?:\w+ )?{_TAKEN}(?:,? (?:or|and) {_TAKEN})*", r"will be refused",
    r"(?:credits?|refunds?) will (?:only )?be (?:given|issued|made) (?:only|if|when)\b", r"(?:any|the|all) deposits? (?:is|are|will be|shall be) (?:forfeited|kept|not refundable)",
    r"(?:can(?:not)?|can't|may|must|do not|don't|only|right to|please|or|and|(?<!had )(?<!have )to) (?:return|cancel|refund|exchange|dispute|decline|void|adjust|redeem|credit)\b",
    r"\d+ (?:[\w.]+ ){1,3}(?:street|st|avenue|ave|road|rd|drive|dr|lane|ln|way|boulevard|blvd|court|ct|place|pl|plaza|square|quay|mews)\b",  # an address: "9 Exchange Place"
    r"(?:returns|refunds|exchanges|cancell?ations?|deposits|disputes|adjustments|credits|claims)\.(?= ?[A-Z~])",  # "4. Returns. Goods may ...": a clause's name
    rf"(?:any |all |each |an )?{_LATE}(?: or {_LATE})? {_MANY}(?: [\w%]+){{0,2}}? {_RULED}", rf"{_MANY} {_LATE} {_RULED}",
)
# A longer sentence with a word of rules in it, that tells of nothing that happened, is one too.
_GENERAL = re.compile(
    r"(?i)\b(?:if|unless|when|once|until|must|may|any|all|every|each|never|policy|reserve|fees?|interest|accrue|assessed|subject to|up to|any ?time|is (?:appreciated|required|requested|recommended)"
    rf"|(?:within|after|over|than|:) \d+ (?:calendar |business )?days|\w{{3,}}s (?:\w+ ){{0,6}}are (?!(?:being|now|{_TAKEN})\b))\b"
)
_HAPPENED = re.compile(
    r"(?i)\byour (?:refund|credit|return|order|payment|charge|card|purchase|money|transaction|exchange|invoice|bill|balance|previous|last)\b|\b(?:the|this) card\b|\byour account will be (?:charged|billed|debited)\b|\byou(?: will|.ll| won.?t) (?:\w+ )*?be charged\b|\bpayment (?:is|will be) (?:taken|collected)\b|\b(?:charged|billed) (?:when|once|until)\b|\bthis (?:order|sale|invoice|bill|payment|purchase|transaction|refund|credit|amount|charge)\b"
    r"|\b(?:has|have|had|was|were|been|did|we've|you've|already|includ\w+)\b|\b(?:refund|credit) (?:will|is|should|may|of|to|in)\b|\bby (?:the |a )?(?:customer|manager|cashier|issuer|bank)\b|\bending \d{4}|\d/\d\d?/\d\d|\d ?% until\b|\b(?:h[eo]ld|kept) back\b|\bnow\b|\bonly if you\b|\bnot required to pay\b"
)
# (a family of words, the harmless phrases with one of them)
_MONEY = (
    # money that comes back, or never went
    (r"credit\w*|crdt\b|[\d.,]+ ?CR\b|cr (?:memo|to|slip|voucher|issued)\b|type:? *cr\b", (
        r"credit (?:cards?|price|limits?|terms|unions?|checks?|approval|reports?|bureaus?|reporting|department|hours?|sale|lines?|or debit)\b", r"(?:debit|visa|master ?card|chip|(?:card|account|tender|payment) type:?|sale|purchase|and|or|/)\W+credit(?! (?:issued|memo|applied|slip|receipt|balance|to))\b",
        r"(?:for|with|without|require\w*) an? credit (?:memo|note)", r"tax credits?", r"store credit only")),
    (r"return(?:s|ed|ing)?\b|rtr?n\b|ret\b|(?:sent|received|given|taken|came|brought|way|coming|dep(?:osit)?s?\.?) (?:\w+ ){0,2}back\b|swap(?:ped)?\b|unwanted|restocked\b", (
        r"(?:items?|goods|merchandise|equipment|purchases?) returned (?:to (?:the )?store within|within|after|without|dirty|damaged|late)", r"returned (?:checks?|cheques?|full|to (?:the )?(?:sender|customer on request))\b", r"checks returned by", r"(?:vehicle|car|truck|trailer) returned",
        r"ret(?:urn)? by:?(?= ?\d)", r"ret\.? policy", r"(?:start|begin|make) a return", r"return (?:this|or (?:exchange|replace)|bottom|top|upper|lower|remittance|stub|portion|coupon|trip|flight)", r"(?:tax|income|federal|state|annual|quarterly|payroll|\d{3,4}\w?) returns?")),
    # what a trade sends back: old cores, empty kegs, pallets
    (r"empties\b|empty (?:kegs?|cylinders?|tanks?|bottles?|cans|crates?|pallets?|cores?)\b|(?:cores?|kegs?|pallets?|cylinders?|crates?|shells?) (?:bank|back|received|rec'?d|rcvd|accepted|picked up|turned in|in(?=\W*(?:\d|$)))|turn-ins?\b|turned in\b", ()),
    (r"re-?fu?nd\w*|refd\b|rfn?d\b|money back|(?:your|the) money (?:is|was|has|will|should|goes|arrives)|back to (?:your|the|original)\b|overpa\w+"
     r"|(?:post(?:s|ed|ing)?|sent|issued|goes|going|paid|put) (?:on)?to (?:your |the |my |original |customer )*(?:card|bank|visa|master ?card|amex|discover|debit)\b", (r"receipt sent to", r"(?:non-?|not )?refundable(?: deposits?)?", r"or your money back", r"money back guarantee")),
    (r"void\w*|cancel\w*", (r"voids? (?:if|where|when|after|unless|without|in)\b", r"warranty (?:is )?void", r"voids? (?:the |your |any )?warranty", r"void(?:ed)?(?: \w+)? +-\$?\d", r"cancel (?:any ?time|at any|before|within|your (?:subscription|plan|membership))")),
    (r"declin\w*", (r"(?:plan|protection|insurance|warranty|coverage|waiver|donation|membership|offer|cdw|ldw|round ?-?up|receipt|bags?)(?: \w+)?\W+(?:was |is )?declined", r"declined (?:the )?(?:protection|insurance|coverage|warranty|waiver|plan)")),
    (r"revers(?:ed|es|ing|als?)\b|charge[ds]? ?-?backs?\b|negative\b|written off|write-?offs?", ()),
    # money that came in
    (r"paid you\b|we (?:pay|paid|owe) you\b|you(?:.ve| have)? (?:received|got) (?:a |the |an )?(?:payment|transfer|money|paid|\$)|(?:paid|due|owed|back|given|issued|cash) to (?:the )?customer\b"
     r"|pay-?outs?\b|(?:your|net|seller) (?:proceeds|earnings)|earnings (?:cleared|paid|released)|buy-?backs?\b|buy ticket\b|in your favou?r\b", ()),
    # paid with something else, or money that was only moved
    (r"trade[ -]?ins?\b|traded in\b|(?:e-?)?vouchers?\b|cash rewards?\b|money orders?\b|cash advance|re-?loads?\b|gift receipt|paid (?:online|on ?line|in (?:the )?app|by app)\b|(?:qty|quantity)\W{0,3}-\d", (
        r"(?:we )?(?:accept|take)s? (?:\w+,? ){0,4}money orders?", r"(?:check|cheque|cash|card)s?,?(?: and| or|,)? money orders?", r"money orders? (?:only|accepted|payable|or|and)\b", r"(?:be|is|are|bills?|if) paid online", r"paid online (?:at|by|or|is|are)\b", r"(?:ask|request|need)\b[^.]{0,20} gift receipt", r"earn[^.]{0,30} cash rewards?", r"no trade[ -]?ins?")),
    (r"try (?:another|a different|again)\b|(?:card|chip) (?:was )?removed\b|(?:insert|swipe|tap) again", (r"(?:come|visit|call)[^.]{0,30} try again",)),
    # an order that is charged when it is sent
    (rf"(?:(?:your|this|the) (?:card|account|payment method|visa|master ?card)(?: on file)?|you)(?: will|.ll| won.?t) (?:not |only |then |now )*be {_CHARGED}|we(?: will|.ll| won.?t)? (?:not |only |then )*{_CHARGE} (?:your|this|the) (?:card|account|payment|visa)"
     rf"|(?:payment|balance|charge|bill|{_CHARGED}) (?:is |will be |to be )?(?:taken |collected )?(?:only )?(?:when|once|until|on|at|before|upon|after) [^.]{{0,40}}?\b(?:ship\w*|dispatch\w*|sent|ready|deliver\w*|arriv\w*|approv\w*|pick ?-?up|collection|complet\w*|leaves)\b"
     r"|(?:payment|balance) (?:is|will be|to be) (?:taken|collected) (?:on|at|in)\b|pay (?:at|on|in|upon) (?:the |our )?(?:hotel|property|pick ?-?up|store(?! or)|arrival|collection|delivery|check-?in)\b|pay (?:when|once) you\b|no payment (?:has been |was )?(?:taken|collected)|pre[ -]?orders?\b|order acknowledge?ment", (
        r"(?:will be|is) (?:charged|billed|debited|paid|collected) (?:automatically )?(?:on|by) (?:the|its) due date", r"tax (?:is |will be )?(?:collected|charged)", r"(?:be|is|are) (?:charged|billed|debited) (?:an? |interest\b|late\b|\$?\d).{0,30}?(?:fee|interest|charge|%)", r"pre-?orders? (?:your|now|online|today|\w+ (?:by|before|for))\b", r"(?:if you|no-?shows?|damages?|smoking)\b[^.]{0,80}? (?:be|is) (?:charged|billed)\b")),
    (r"disput\w*", (r"(?:any|or|and|billing|no|fee) disputes?\b",)),
    (r"exchang\w*", (r"exchange (?:online|server|rate|or|only)\b", r"(?:heat|core|parts|foreign|cf|lb|tank|cylinder|propane|bottle) exchang\w*")),
    (r"adjust\w*|reimburs\w*|rebate\w*", (
        r"adjustable", r"(?!(?:price|credit|invoice|bill|balance|account|billing|payment|total|order|your|the|this|an|less|after|with|was|is|were|been|sale|goodwill|courtesy|customer) )[a-z]{3,} (?:cost |rate |price )?adjust(?:ed|ments?)", r"reimbursable")),
    (r"pending|upcoming|failed|holds?\b|held\b|pre-?auth\w*|temporary auth\w*|authori[sz]ation\b|next (?:invoice|bill)\b|prepa(?:y|id)\b|unsuccessful\w*|incomplete|insufficient|suspended|renews? soon|trial\b"
     r"|undone|abandoned|bounced|refused|rejected|denied|timed out|no sale\b|awaiting|expected charge|(?:card|payment|transaction) (?:not accepted|error|ended)", (
        r"authori[sz]ation (?:code|no\b|number|form)", r"authori[sz]ation\W*#?\w*\d", r"(?:to|please|we|can) hold\b", r"hold (?:harmless|onto)\b", r"(?:free|start|get|try) (?:\w+ )?trial (?:today|now)")),
    (r"not (?:be |been |yet )?(?:a )?(?:charged?|billed|debited|completed|processed|approved|successful|honou?red|collected|received)\b|processed\b|(?:being|is|in) process(?:ing)?\b|unable to|(?:did|could) ?(?:not|n.t)\b|not final|(?:being|under) review(?:ed)?", (r"processed (?:by|through|via)\b",)),
    (r"scheduled", (r"auto ?-?pay is scheduled", r"(?:next|regularly) scheduled", r"scheduled (?:delivery|service|maintenance|pick ?-?up|appointment|visit)")),
    # an old bill in the sum of this one
    (r"past[ -]?due|over ?-?due|unpaid|not (?:yet )?paid|arrear\w*|ow(?:ed|ing)\b|delinquen\w+|unsettled|non-?payment|collections\b|collection (?:agency|notice)", (r"billed (?:\w+ ){0,3}in arrears",)),
    (r"outstanding", (r"outstanding (?:service|support|quality|customer|work|value|job|results)",)),
    (r"prev\b|previous(?:ly)?\b|prior\b|last (?:bill|invoice|month|statement|balance|period|charges|time)|(?:old|older|earlier|past) (?:balance|invoice|bill|amount|charges)|also open|open since|short (?:on|by|paid|pay\w*)\b|(?:was|is|were) [$\d.,]+ short\b|from before|remaining\b", (
        r"(?:previous|prior|last)(?: meter)? (?:read(?:ing)?s?|visit|service|usage)\b", r"(?:previous|prior|prev)\W+[\d,]+ +(?:present|current|curr)\b", r"(?:reading|read|meter):? +previous", r"prior (?:to|written|authori[sz]ation|approval|notice|consent)\b", r"for your (?:previous|prior) (?:payment|order|business)",
        r"(?:compared (?:to|with)|than|vs\.?|same|usage|average) last (?:month|period)", r"since (?:your |the )?last (?:bill|invoice|statement)", r"\w+ remaining\b(?! (?:balance|amount))")),
    (rf"(?:still |left )?open (?:invoices?|items?|balance|amounts?|bills?)|still (?:open|due)|(?:carried|brought) (?:over|forward|from|in)\b|(?:bal(?:ance)?|carry)\.? ?-?(?:over|forward|fwd)|b/f\b|fwd\b|{_MONTH}(?:.s)? (?:invoice|bill|balance|charges|statement)\b|installments?\b", (r"carried forward(?= +\$?\d)",)),  # the sum of a page: one that is in the total is no page's, and then nothing adds up
    (r"balances?\b", (r"balance (?:is )?(?:due|payable)\b(?! (?:at|before|when|up ?on|on) (?:pick|deliver|complet|arriv|install))", r"balance on your (?:loyalty|rewards) card", r"(?:points?|rewards?|loyalty|snap|ebt|low|tire|wheel|card|account) balance")),
    # paid already, in part, or by something that is no money of now
    (r"settled\b|nothing to pay|no (?:payment|amount) (?:is |was )?(?:due|needed|required)|already\b|has been paid|down ?payment|advance (?:payment|invoice)|prepayment|lay-?away|(?:pay|me) later\b|on (?:the |your )?tab\b"
     r"|redeem(?:ed|ption)|applied\b|will be (?:invoiced|billed)|(?:invoice|bill) to follow|gift ?card\b"
     r"|(?:paid (?:by|with|from|using)|charged? to):? (?!(?:your |the |a |my |same )*(?:visa|master|amex|american|discover|card|credit card|debit|cash|check|cheque|ach|eft|wire|bank|zelle|venmo|paypal|apple|google|phone|online|account|january|\d))", (
        r"if (?:you|payment) ha(?:ve|s) already [^.]*", r"(?:win|chance|buy|give|get|purchase|enter)\b[^.]{0,60}? gift ?card\b", r"(?:discount|coupon|promo\w*|tax|savings|fee|surcharge|price)s? applied")),
    (r"(?:house|store|trade|charge|a/r) (?:account|acct|charge)\b|on (?:account|acct)\b|(?:on|to) (?:your |the |our |customer )?(?:account|acct)\b", (
        r"(?:log ?in|sign ?in|sign ?up|go|visit|access)(?: \w+)? (?:to|for) (?:your |a |an |the )?(?:online |store |house |charge )*(?:account|acct)", r"pay to (?:account|acct) \d", r"(?:on|to) your (?:account|acct) (?:number|page|settings|online)")),
    (r"deposits?\b|retainers?\b", (r"(?:bottle|can|container|keg|pallet|core|crv|direct|refundable) deposits?\b", r"(?:require\w*|and) a (?:credit card and a )?deposit", r"security deposit on file", r"monthly retainer")),
    (r"points\b", (
        r"(?<!with )(?<!less )(?<![\d,])(?:\d[\d,]*|earn(?:ed)?|bonus|total|your|fuel|rewards?|loyalty|collect|more|double) points\b(?! (?:used|applied|redeem))", r"points? (?:balance|earned|to (?:next|go)|until|this|available|total|expire|on|:)", r"points +\d")),
)
# The whole paper is something else than a bill or a receipt. Beside an amount it is a thing that was bought: "Draft beer 7.00".
_WHOLE = (
    (r"estimate[sd]?\b|quot(?:e[sd]?|ation)\b|bid\b|proposals?\b|draft\b|pro ?-?forma", (
        r"(?:free|request a|get a|for an?(?: \w+)?|online|per(?: \w+)?) (?:estimates?|quotes?|proposal|bid)\b", r"(?:(?:per|from|see) )?(?:our |your |the )?(?:estimate|quote|quotation|proposal|bid) ?(?:no\.?|number|#|nr\.?|date|:)\W* *[\w/-]*\d[\w/-]*", r"(?:per|from|see) (?:our |your )?(?:estimate|quote|quotation|proposal|bid) (?:dated|\d)",
        r"estimates of\b", r"quoted prices?\b", r"estimated (?:tax|sales tax|delivery|arrival|read(?:ing)?|usage)", r"(?:please )?quote (?:this|the|our|your|invoice|number)")),
    (r"copy\b|duplicate\w*|re-?print\w*|samples?\b|specimen|dup\b|practice (?:receipt|mode|sale)|demo\b|training(?: (?:mode|slip|receipt|only))?(?=\W*$)|test only|test (?:transaction|receipt|mode|sale|print|invoice)\b", (r"(?:customers?|merchants?|cardholders?|guests?|clients?|store|members?|file|office|remittance|hard|keep a|a)(?:'s)? copy\b", r"copy paper")),
    (r"not (?:an? )?(?:valid |original )*(?:bill|invoice|sale|receipt)\b|not valid (?:as|for (?:payment|expense))|do not (?:pay|honou?r|remit)|no remittance|not payable|informational|for information only|disregard|in error\b|by mistake|contested|no charge\b|for (?:your|our) records", (
        r"do not pay (?:the|by|in|with|cash|workers)\b(?! (?:bill|invoice|amount))", r"(?:keep|retain|save|print)\b[^.]{0,40}? for your records")),
    (r"remind\w*|final demand|(?:account|monthly) statement\b|statement of account|(?:second|third|2nd|3rd|final) (?:notice|copy|mailing|request)|correct(?:ed|ion)\b|revised\b|amended\b|(?:replaces|supersede[sd])\b|replaced by|replacement (?:invoice|bill|receipt)|consolidated"
     r"|re-?issued|re-?bill\w*|preliminary|interim|price change|(?:your|shopping) cart\b|complete your (?:order|purchase)|reservation\b", (r"reservation (?:no\.?|number|#|id|code|for|:|\w*\d)", r"(?:your|the|with|of) reservation")),
)
# Only on a bill: a receipt may well say that the money was taken.
_OWED = (
    # it is paid
    (r"collected\b|debited|drafted|withdr[ae]wn?|cleared\b|charged\b|received with thanks|we took\b|taken care of|for paying\b|(?:check|cheque|chk|ck(?= ?#))\W{0,3}(?:(?:no|number)\W{0,3})?\d{3,}"
     r"|(?:ach|bank|direct|auto\w*) (?:debit|withdrawal|draft)\b|ow(?:e|es)(?: us)? nothing|nothing (?:is |more is |further is )?(?:due|owed|needed|required)|due\W{0,4}(?:none|nil|zero|nothing)\b|(?:do not|don't|no need to) (?:send|mail)\b", (
        r"will be (?:\w+ )?(?:collected|debited|drafted|withdrawn|charged)", r"(?:is|are|be|fees?|interest|also|not) charged\b", r"charged (?:at|by|per|monthly|interest|for (?:late|returned))\b", r"(?:tax|taxes) collected",
        r"(?:by|via|or|and|for|with|through|use|accept|up|our|an?) (?:\w+ )?(?:ach|bank|direct|auto\w*) (?:debit|withdrawal|draft)", r"(?:ach|bank|direct|auto\w*) (?:debit|withdrawal|draft) (?:is|form|authori[sz]ation|available|accepted)",
        r"for paying (?:on time|promptly|your bills? on)", r"(?:do not|don't) (?:send|mail) (?:cash|currency|coins?|correspondence|original|payments? to)\b")),
    # they owe us
    (r"allowances?\b|claim(?:s|ed)?\b|in your favou?r|we owe\b|owed? (?:to )?you\b|(?:off|from|against) (?:your |the )?next (?:payment|order|bill|invoice)|(?:off|from) what you owe|(?:send|mail|issue) you a (?:check|cheque|refund)|deducted\b|rma\b|type\W+cm\b|goodwill|(?:goods|items) back\b", (
        r"claims? (?:no\.?|number|#|id|date)", r"(?:to|you) claim\b", r"an? (?:\w+ )?rma\b", r"baggage claim", r"(?:fuel|freight|meal|travel|tax|tare|weight) allowances?\b")),
    # only a part is asked now, or nothing yet
    (r"(?:equal|\d+) (?:equal |monthly |quarterly )?parts of\b|equal (?:parts|payments)|half now|\d+ ?% (?:now|down|up ?front|(?:on|at|upon) (?:completion|delivery|signing))|(?:hold|held|kept) back|\d+ ?% (?:\w+ ){0,2}until\b|retain(?:age|ed)\b|the rest (?:at|on|when|upon|after)\b", (r"retained by", r"retained for")),
    (r"customs (?:purposes|only|value)|for customs\b|only if you\b|offer (?:is )?(?:good|valid)\b|no obligation|not (?:required|obliged|obligated) to pay|solicitation", ()),
)


def _words(groups) -> re.Pattern:
    return re.compile(r"(?i)(?<!\w)(?:" + "|".join(words for words, _ in groups) + ")")


def _phrases(groups) -> re.Pattern:
    return re.compile(r"(?i)(?<!\w)(?:" + "|".join([*_RULES, *(phrase for _, some in groups for phrase in some)]) + ")")


_ANY, _TURNS = {"bill": _words(_MONEY + _WHOLE + _OWED), None: _words(_MONEY + _WHOLE)}, {"bill": _words(_MONEY + _OWED[1:3]), None: _words(_MONEY)}
_HARMLESS = {"bill": _phrases(_MONEY + _WHOLE + _OWED), None: _phrases(_MONEY + _WHOLE)}
# what stands beside the total itself, or closes a card slip: "Balance 42.50", "Credit 42.50"
_SAME = {"bill": re.compile(r"(?i)\b(?:balance|outstanding|on (?:account|acct))\b"), "expense": re.compile(r"(?i)\b(?:balance|outstanding|credit)\b")}
# on a credit these are why it was given; what matters there is whether it is used already, or was paid back
_WHY = re.compile(r"(?i)\b(?:credit(?:ed)?|return(?:s|ed)?|exchang\w*|adjust\w*|rebate\w*|cancel\w*|overpa\w*|(?:applied )?(?:on|to) (?:your |the |a )?account|balance)\b|[\d.,]+ ?CR\b")
_USED = re.compile(
    r"(?i)\bapplied\b(?! to (?:your |the |a )?(?:account|next|future))|\bused\b|\bexpired?s?\b|\b(?:visa|master ?card|amex|american express|discover|card)\b.{0,20}(?:\bending|[x*•]{2}|\.{3}).{0,8}\d{4}\b"
    # or paid out: "our check 5512 is enclosed", "paid to your bank account", "we took this off invoice 418"
    r"|\b(?:our|a|the|this) (?:check|cheque)\b(?! (?:will|to follow))|\b(?:check|cheque)\W{0,3}(?:no\W{0,3})?\d{3,}|\b(?:paid|sent|wired|transferred|deposited) (?:back )?(?:to|into|in|out|by|on)\b|\bto your bank\b|\bdirect deposit\b|\b(?:took|taken|deducted) (?:\w+ ){0,3}?(?:off|from)\b"
    r"|(?<!previous )(?<!opening )\b(?:credit|balance|remaining)\b.{0,40}\b0[.,]00\b"
)
# the head of a paper names it: "RETURNS" there is one, at the foot it stands over the house's rules
_FOOT = re.compile(r"(?i)\W*(?:returns|refunds|exchanges)(?: (?:and|&|or) (?:returns|refunds|exchanges))*\W*")
_CLAUSE = re.compile(r"(?i)[\W\d]*(?:cancell?ations?|deposits|disputes|adjustments|credits|claims)\W*")  # over a sentence of rules only
_OLD = re.compile(r"(?i)past|overdue|unpaid|outstanding|prev|prior|last|(?:carried|brought|balance|carry)\b")
_STOP = re.compile(r"(?:(?!   |[.!?] ).)+")  # one sentence of a cell
_GOES_ON = re.compile(r"(?i)(?:\b(?:an?|the|and|or|of|for|to|with|by|in|if|be|is|are|not|no|your|full|any)|,)$")
_A_BILL = re.compile(r"(?i)^\W*(?:invoice|inv|bill)\b[^$]{0,30}\d(?: {3,}\d\d?/\d\d?/\d{2,4})? {3,}\$?[\d,]+\.\d\d$")  # another one, in the sum of this
# "STARTER CORE 48.00", "KEG SHELL 60.00": who has nothing else on the slip brought it back. "Foam core" is a board
_SENT_BACK = re.compile(r"(?i)^\W*(?:\d+ )?(?:(?:old|used) )?cores?\b(?! (?:charge|drill|bit|board|cable|wire|door|sample))|(?<!foam )(?<!solid )(?<!hollow )\bcores?\W*(?:   |$)|\bempties\b|\bkeg (?:shells?|deposits?)\b")
_THING = re.compile(r"(?i)\b(?:sub ?-?total|total|tax|amount|balance)\b")
# the total with its minus right on it, beside the card: a hotel prints a payment so, and a shop what it gave back
_TENDER = re.compile(r"(?i)\b(?:visa|master ?card|amex|american express|discover|debit|card|paid|payment|tender\w*)\b")
_MINUS = re.compile(r"(?<!\S)(?:[-\u2212\u2013]\$?|\$[-\u2212\u2013]|\(\$?)\d[\d,]*\.\d\d\b|\d\.\d\d[-\u2212\u2013](?!\S)")
_GIVEN = re.compile(r"<\$?\d[\d,]*\.\d\d>|\d\.\d\d ?R\b")  # the minus of some tills
_COLUMN = re.compile(r"(?i)(?:date|description|details|service|item|qty|quantity|rate|price|tax|total|amount|charges?|payments?|credits?|debits?|adjustments?|balance|previous|present)")
_PAYS = re.compile(r"(?i)\bpayments?\b|\bpaid\b|\breceived\b|\bthank")
_CENTS = re.compile(r"\d[.,]\d\d\b")


def asks(lines: list[tuple[str, set]], total, kind: str, name: str = "", on=None) -> list[str]:
    """The sentences and lines a person has to look at. `lines`: each with its
    amounts, without a minus; `kind`: "expense", "bill" or "vendor_credit";
    `name`: who it is from, for "Balance Fitness" is only a name; `on`: its date."""
    paid = set().union(*(found for text, found in lines if _PAYS.search(text))) - {total}
    first = next((n for n, (text, _) in enumerate(lines) if _CENTS.search(text)), len(lines))
    any_, turns, harmless = (by.get(kind, by[None]) for by in (_ANY, _TURNS, _HARMLESS))
    out = _earlier_months(lines, total, on, paid) if kind == "bill" and on else []
    if kind == "expense":
        things = [text for text, found in lines[: next((n for n, (text, found) in enumerate(lines) if found and _THING.search(text)), 0)] if found - {0}]
        if things and all(map(_SENT_BACK.search, things)):
            out.append(_around(things[0], 0))
        out += [_around(text, 0) for text, found in lines if total in found and (_TENDER.search(text) and _MINUS.search(text) or _GIVEN.search(text))]
    for text, found in ((whole[a : a + 400], found) for whole, found in _sentences(lines, first) for a in range(0, len(whole), 350)):
        money = found - {0}
        if kind == "vendor_credit" and (used := _USED.search(text)):
            out.append(_around(text, used.start()))
        if found and not money or sum(bool(_COLUMN.fullmatch(cell)) for cell in text.split("   ")) > 2:
            continue  # "Past due 0.00"; "Charges   Credits   Balance" stands over columns
        rest = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", _blank, text, flags=re.I) if name else text
        rest = harmless.sub(_blank, _STOP.sub(lambda m: m[0] if _HAPPENED.search(m[0]) or not _GENERAL.search(m[0]) or len(m[0].split()) < 5 else _blank(m), rest))
        if kind == "vendor_credit" or total in money:
            rest = _SAME.get(kind, _WHY).sub(_blank, rest)
        if money and total not in money and (hit := _A_BILL.search(text)):
            out.append(_around(text, hit.start()))
        for hit in (any_ if not money or total in money else turns).finditer(rest):
            # last month's bill is none of this one when its payment stands on the paper too
            if not (money and money <= paid and _OLD.match(hit[0])):
                out.append(_around(text, hit.start()))
                break
    return list(dict.fromkeys(out))


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_A_MONTH = re.compile(  # "November service", "Nov 2026", "11/30/2026", "11/08"
    rf"(?i)(?<![\w/.-])(?:(?P<name>(?!may\b){_MONTH}|(?-i:May|MAY)(?= \d|\W*$|(?-i: [a-z]+)))\b\.?(?: \d\d?(?!\d))?,?(?: (?P<y>20\d\d))?|(?P<m>\d\d?)/\d\d?(?:/(?P<y2>20\d\d|\d\d))?(?![\d/]))"
)


def _earlier_months(lines, total, on, paid: set) -> list[str]:
    """A line of the sum for a month before the bill's own, beside one for that month: "November service 89.99" over
    "December service 89.99" is last month's bill, which is in the books. A line that begins with its day is work done then."""
    old, now = [], False
    for text, found in lines:
        money = found - {0}
        if not money or total in money or money <= paid or _PAYS.search(text) or re.search(r"-\s?\$?\d[\d,]*\.\d\d", text) or re.match(r"\W*\d", text):
            continue
        months = []
        for m in _A_MONTH.finditer(text):
            month = _MONTHS.index(m["name"][:3].lower()) + 1 if m["name"] else int(m["m"])
            year = int(m["y"] or m["y2"] or 0)
            if 1 <= month <= 12:
                # without its year it is the nearest one
                months.append((year + 2000 * (year < 100) - on.year) * 12 + month - on.month if year else (month - on.month + 6) % 12 - 6)
        if months:
            now = now or max(months) >= 0
            old += [text] * (max(months) < 0)
    return old if now else []


def _blank(m: re.Match) -> str:
    return "~" * len(m[0])


def _sentences(lines, first: int):
    """The lines, with those of one sentence put together: "Items can be returned for a full / refund"."""
    out = []
    for n, (text, found) in enumerate(lines):
        if n > first and (_FOOT.fullmatch(text) or _CLAUSE.fullmatch(text) and n + 1 < len(lines) and len(lines[n + 1][0].split()) > 5 and (_GENERAL.search(lines[n + 1][0]) or not _HAPPENED.search(lines[n + 1][0]))):
            continue
        if out and len(out[-1][0]) < 400 and "   " not in out[-1][0] + text and (text[:1].islower() or _GOES_ON.search(out[-1][0])):
            out[-1] = (f"{out[-1][0]} {text}", out[-1][1] | found)
        else:
            out.append((text, found))
    return out


def _around(text: str, at: int) -> str:
    """The sentence that holds this place, short enough to be quoted."""
    a = max([0, *(i + 2 for x in (". ", "! ", "? ") if (i := text.rfind(x, 0, at)) >= 0)])
    ends = [i for x in (". ", "! ", "? ") if (i := text.find(x, at)) > 0]
    if at - a > 70:
        a = text.rfind(" ", 0, at - 50) + 1
    return text[a : min(ends) if ends else len(text)].strip(" .")


# What an office stamps on a paper, as a text reader sees it: "PA ID", "V0ID", "PAlD 12/15/2026"
_STAMPS = {re.sub(r"[ L]", lambda m: "I" * (m[0] == "L"), w): w for w in (
    "PAID", "VOID", "VOIDED", "CREDIT", "CREDITED", "CANCELLED", "CANCELED", "COPY", "DUPLICATE", "DRAFT", "REFUND", "REFUNDED", "RETURNED", "PAST DUE", "OVERDUE", "ESTIMATE", "QUOTE", "PROFORMA", "FINAL NOTICE",
)}  # fmt: skip
_MORE = re.compile(r"(?:COPY|INVOICE|MEMO|RECEIPT|NOTICE)?")
_PAID_HOW = re.compile(r"(?:INFUII|BY|ON|DATE|CHECK|CK|CASH|ACH|JAN|FEB|MAR|APR|MAY|JUN|JUI|AUG|SEP|OCT|NOV|DEC)[A-Z]{0,20}")


def stamp(text: str) -> str | None:
    """The word of a stamp, when a small picture says nothing else: a logo is read as well, and is none."""
    plain = re.sub(r"[^A-Z]", "", re.sub(r"[1L|!]", "I", text.upper().strip(" |!.,:;-_").replace("0", "O")) if re.search(r"[A-Za-z]", text) else "")
    for seen, word in _STAMPS.items():
        rest = plain.removeprefix(seen)
        if rest != plain and (_MORE.fullmatch(rest) or word == "PAID" and (_PAID_HOW.fullmatch(rest) or not rest.strip("IO"))):
            return word
    return None
