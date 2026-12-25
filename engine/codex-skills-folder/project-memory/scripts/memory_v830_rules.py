# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.3.0: a sentence of the person that sounds like a standing instruction.

"From now on put the total at the top", "never push without asking me": said once in a chat, such a sentence is meant
for all later work, and it is lost when the chat ends unless somebody saves it. The hook that sees each message looks
for one with the words below and, when it finds one, adds a short note for the chat: if the person means it for later
work too, save it as a rule that waits for their OK. The chat decides, the person accepts or declines; nothing is saved
here and no text is kept.

A sentence counts when it says "later too" (LATER) and asks for something (ASKS), and does not say "only now" (ONCE).
Code, quotes and pasted text are not the person's words. Plain word lists, no model: a look takes under a millisecond.
"""
from __future__ import annotations

import re

MOST = 3000            # of a long message only its first and its last part: what a person pastes stands in between
LONGEST_QUOTE = 280

# What is not the person speaking: pasted blocks, code, lines quoted with > .
_PASTED = re.compile(r'<pasted_content\b[^>]*>.*?</pasted_content>|```.*?(?:```|\Z)|^[ \t]*>.*$', re.S | re.M)
_QUOTED = re.compile(r'"[^"\n]{1,300}"|“[^”\n]{1,300}”|`[^`\n]{1,300}`|(?<!\w)[\'‘][^\'‘’\n]{2,120}[\'’](?!\w)|https?://\S+')
_ENDS = re.compile(r'(?<=[.!?…])["”\')\]]*\s+(?=\S)|\n+')
_SHORT_FORMS = re.compile(r'\b(?:e\.g|i\.e|etc|approx|vs|no|mr|mrs|ms|dr|st)\.$', re.I)

_VERBS = ('accept|act|add|agree|allow|always|answer|approve|ask|assign|assume|attach|avoid|back|base|be|bear|begin|book|break|bring|build|bundle|'
          'call|cancel|cap|capitali[sz]e|carry|change|charge|check|choose|cite|clean|clear|close|colou?r|combine|comment|commit|compare|compress|confirm|consider|'
          'convert|copy|count|create|credit|crop|cut|date|default|define|delete|deliver|deploy|describe|disable|discount|discuss|do|document|don\'?t|dont|'
          'double[- ]check|draft|draw|drop|duplicate|edit|email|embed|enable|end|enter|escape|estimate|exclude|expect|explain|export|fill|filter|finish|fix|flag|'
          'focus|follow|force|format|forward|generate|get|give|go|group|guess|handle|have|hide|highlight|hold|ignore|import|include|indent|inform|insert|install|'
          'invent|invoice|issue|join|keep|label|launch|lead|leave|let|limit|link|list|load|lock|log|look|lower|maintain|make|map|mark|match|measure|mention|merge|'
          'mock|modify|move|name|never|note|notify|number|offer|omit|only|open|order|organi[sz]e|overwrite|pad|park|paste|pay|phrase|pick|pin|place|plan|'
          'post|prefer|prefix|prepare|present|preserve|price|print|prioriti[sz]e|process|produce|proofread|propose|protect|provide|publish|pull|push|put|quote|'
          'raise|reach|read|rebuild|recommend|record|redirect|reduce|refactor|refer|refund|reject|release|remember|remind|remove|rename|render|repeat|replace|reply|'
          'report|resize|resolve|respect|respond|restart|restore|retry|return|reuse|revert|review|rewrite|rotate|round|run|save|say|scale|schedule|screen|search|'
          'select|send|separate|set|settle|share|ship|shorten|show|sign|simplify|skip|sort|speak|spell|spend|split|squash|stage|start|state|stay|stick|stop|store|strip|submit|'
          'suggest|summari[sz]e|surround|swap|switch|sync|tag|take|talk|target|tell|test|throw|tidy|time|touch|track|transfer|translate|treat|trim|trust|try|turn|type|'
          'update|upload|use|validate|verify|wait|warn|watch|word|work|wrap|write')
_LEAD = (r'(?:^\W*|[,;:–—(-]\s*|\b(?:and|but|then|so|also|please|pls|plz|just|ok|okay|oh|hey|btw|actually|instead|again|too|yes|no|thanks|cheers|'
         r'first|now|can you|could you|can we|could we|would you|will you|you(?:\'ll)? (?:should|must|need to|have to|can)|'
         r'we (?:should|must|need to|have to)|(?:remember|sure|want (?:you|it|them|this|that)|like you|need you|prefer you|expect you|ask you|asked you|try|got|get used) to)\s+)')
# What stands before a word that is told, not asked: "every time I open it", "I shall be".
_NOT_TOLD = ''.join(r'(?<!\b' + word + ' )' for word in ('i', 'you', 'we', 'they', 'he', 'she', 'it', 'u', 'to', 'who', 'that', 'people', 'users', 'visitors', 'customers', 'guests',
                                                         'will', 'would', 'shall', 'can', 'could', 'may', 'might', 'did', 'does', "don't", "didn't", "doesn't", "won't", "can't",
                                                         'the', 'a', 'an', 'my', 'our', 'your', 'his', 'her', 'their', 'its', 'this', 'of', 'in', 'on', 'at', 'for', 'with', 'by', 'from'))
_WE = r'(?:you|we|u|y\'?all|you guys)'
_EVERY = r'(?:all|any|every|each)'
# The word an order begins with, wherever it can only be one: not a subject, a joining word or a helper verb.
_DO = (r'(?!(?:i|you|we|he|she|they|it|u|the|a|an|this|that|these|those|there|here|is|are|was|were|am|be|been|my|our|your|his|her|their|its|some|any|all|every|each|no|not|'
       r'which|who|whose|what|when|where|why|how|if|and|or|but|so|because|since|as|than|then|for|from|of|in|on|at|by|with|to|will|would|can|could|should|must|may|might|'
       r'has|have|had|does|did|thanks|thank|sorry|yes|yeah|ok|okay|hi|hello|maybe|perhaps|even|especially|including|unless|until|while|one|two|three|people|everyone|everything|'
       r'someone|something|nothing|nobody|usually|sometimes|often|probably|otherwise|however|though|\w+ly|\w+ed|\w+ing)\b)[a-z]{2,}\b')
# Somebody who is not in the conversation, or the person using the thing they build: "every time I open the app it ...".
_USER = (r'(?! (?:i|he|she|they|it|someone|somebody|anyone|people|customers?|users?|visitors?|guests?|a|an|the)\b'
         r'(?!(?: \w+)? (?:give|send|ask|tell|say|paste|upload|mention|share|show|want|write|type|drop|change|add)\b))')

# "later too", said outright.
_OUTRIGHT = re.compile('|'.join((
    r'\b(?:from|as of|starting) (?:now|here|this point|today|this moment)(?: on(?:wards?)?| out| forwards?)?\b(?! (?:to|until|till)\b)',
    r'\b(?:going|moving|carrying) forwards?\b', r'\bhence ?forth\b', r'\bin (?:the )?future\b(?! (?!and|or|but|so|please|when|if|we|you|i\b|it|this|that|the\b|just|only|always|never|don|do\b|make|use|for\b|with|on\b|too|as\b|can|could)\w)',
    r'\b(?:for|on|with|in|to|of|all|any|every|and) (?:all |any |every )?(?:our |my )?(?:future|subsequent) (?!proof|tense)\w+', r'\b(?:all|any|every) (?:later|further|new) (?:ones?|\w+s)\b', r'\banything new\b',
    r'\bas a (?:general |standing |golden |blanket |hard |strict )?(?:rule|principle|policy)\b', r'\bas a (?:general|standing) thing\b', r'\bas a matter of (?:course|principle)\b', r'\bas standard\b',
    r'\b(?:project|house|standing|general|golden|hard|firm|permanent|blanket) (?:rule|requirement|instruction|policy|convention|preference)s?\b',
    r'\b(?:make|call|consider|treat) (?:it|this|that) (?:a|the|our|my) (?:rule|habit|standard|default|norm|policy|convention)\b',
    r'\bmak(?:e|ing) it standard\b', r'\b(?:get|got|getting) (?:in|into) (?:the|a) habit\b', r'\bhabit of\b', r'\ba habit to\b',
    r'\b(?:our|my|the|your|a) (?:new )?(?:default|standard|convention|policy|preference|norm) (?:for|on|when|here|is|should)\b',
    r'\b(?:our|my) (?:new )?(?:default|standard|usual|normal|house|preferred) (?:[\w-]+ ){1,3}(?:is|are|should|will be)\b',
    r'\bby default\b', r'\bfor the (?:rest|remainder|duration|lifetime|life|length|course) of\b', r'\bfor (?:the|this) (?:whole|entire|full) (?!day|week|weekend|month|evening|morning|afternoon|night|table|family|amount)\w+',
    r'\bacross (?:the (?:whole|entire|board|site|project|repo|codebase|app|range|catalog(?:ue)?)|all|every|our)\b',
    r'\bunless (?:i|we|i\'?ve|we\'?ve|i have|we have|i\'?m) (?:\w+ )?(?:say|said|says|tell|told|ask|asked|approve[ds]?|agree[ds]?|discuss(?:ed)?|ok|okay|confirm(?:ed)?|'
    r'request(?:ed)?|clear(?:ed)?|decide[ds]?|mention(?:ed)?|want(?:ed)?|specify|specified|sign(?:ed)? off)\b',
    r'\bunless (?:told|asked|instructed|stated|specified|agreed|noted|otherwise)\b', r'\buntil (?:(?:i|we) (?:say|tell you)|told|further notice)\b',
    r'\bonly (?:when|if|after|once|with) (?:i|we|my|our)\b(?! (?:have|get|had)\b)',
    r'\bwithout (?:asking|checking with|telling|consulting|running it (?:by|past)|showing) (?:me|us)\b',
    r'\bwithout (?:me|us) (?:\w+ )?(?:seeing|checking|approving|agreeing|reading|signing|saying|knowing|asking)\b',
    r'\bwithout (?:my|our) (?:ok|okay|approval|permission|say[- ]so|sign[- ]off|go[- ]ahead|consent)\b',
    r'\bask (?:me |us )?(?:first|before)\b', r'\b(?:no need to|(?:don\'?t|do not) (?:need|have) to|needn\'?t) (?:ask|check with|tell|confirm with)\b',
    r'\b(?:each|every) (?:single )?time\b' + _USER, r'\bany ?time (?:' + _WE + r'|i|there|something)\b' ,
    r'\bwhenever\b(?! (?:(?:you|u)(?:\'re)? (?:get|have|can|like|want|feel|fancy|are free|are ready|are done|free|ready|done)|suits|works|possible|convenient|it suits|is good)\b)' + _USER + r'(?= \w)',
    r'\bwherever\b(?= \w)', r'\bwhichever\b', r'\bfor next times?\b', r'\bnext time\b(?! (?:i|he|she|they|it)\b)', r'\bas (?:we|you) (?:go|build|write|work|progress|carry on|move on)\b', r'\bas (?:our|the|my|a) (?:new )?(?:default|standard|usual|convention|rule|norm)\b', r'\brunning (?:list|tally|log|total|record|note)\b',
    r'\b(?:each|every) (?:day|week|month|quarter|year|morning|evening|night|monday|tuesday|wednesday|thursday|friday|saturday|sunday|session|release|commit|change|edit|update|reply|answer)\b',
    r'\bsource of truth\b', r'\bi always want\b', r'\bi never want (?:you|us|any)\b', r'\b(?:bear|keep) (?:that|this|it) in mind\b',
    r'\b(?:now and )?(?:forever|for ever|for good|permanently)[.!]?$', r'\balways[.!]?$', r',? ever[.!]*$', r'\b(?:never|don\'?t|dont|do not) ever\b', r'\bat all times\b', r'\bever again\b',
    r'\b(?:don\'?t|dont|do not|never|stop)\b.*\bagain\b', r'\b(?:don\'?t|dont|didn\'?t|do not|never|not|no)\b.*\banywhere\b', r'\b(?:don\'?t|dont|do not|never|no)\b.*\bin any of\b',
    r'\b(?:when|if) in doubt\b', r'\bif you(?:\'re| are)(?: ever)?(?: not| un)\s?(?:sure|certain|clear)\b', r'\bif (?:you|we) ever\b',
    r'\bin (?:all|every|each) (?:of )?(?:the |our |my |your )?(?:version|repl(?:y|ie)|answer|email|report|commit|file|message|draft|page|post|update|summar(?:y|ie))s?\b',
    r'^\W*(?:(?:and|also|so|btw|oh)\W+)*for (?:all|any|every|each) (?!\d|of (?:the|these|those)\b)\w+', r'^\W*(?:whatever|no matter)\b',
)), re.I)
# always / never: said to somebody ("always round up"), not told about something ("it always crashes").
_ALWAYS = re.compile(_LEAD + r'(?:always|never) (?:\w+ly )?(?:' + _VERBS + r')\b(?! (?:mind|on (?:sundays?|weekends?)|until|till|late|up)\b)', re.I)
_ALWAYS_SHOULD = re.compile(r'\b(?:should|must|needs? to|ha(?:s|ve) to|ought to|want (?:it|them|you|this|that|\w+) to|like you to|remember to) (?:always|never)\b'
                            r'|\b(?:always|never) (?:should|must)\b|\bshould(?:n\'?t| not) ever\b|\b(?:is|are) (?:always|never) to\b'
                            r'|\b(?:in|on|for) (?:this|the|our) \w+,? we (?:always|never|only|don\'?t|do not) (?:' + _VERBS + r')\b'
                            r'|\bwe (?:always|never) (?:' + _VERBS + r')\b(?! (?:up|a|an|to)\b)', re.I)
# "every time someone signs up", "whenever a class moves": about a thing, so only with a plain order beside it.
_EVERY_TIME = re.compile(r'\b(?:each|every|any) ?(?:single )?time\b|\bwhenever\b', re.I)
# A sentence about every case of something the two of them do.
_EACH = re.compile('|'.join((
    r'\bfor ' + _EVERY + r'(?: of)?(?: the| our| my| your| more| new| other| these| those)? [\w-]+',
    r'\b' + _EVERY + r'(?: the| our| my| new| more| other| future)? [\w -]{2,30}? (?:that |which |where |when )?' + _WE + r'(?:\'(?:re|ll|ve|d))? (?!\w+ed\b|made\b|did\b|wrote\b|sent\b|had\b|got\b|gave\b|took\b|found\b|said\b|were\b|was\b|have\b)\w+',
    r'\b' + _EVERY + r'(?! of the\b)(?: our| my| your| new)? [\w -]{2,40}? (?:should|must|needs? to|ha(?:s|ve) to|gets?|goes?|go|ought to|shall)\b',
    r'\b' + _EVERY + r' [\w -]{2,40}? to (?:be|go|have|use|start|end|come|stay)\b', r'\bany (?:new )?[\w-]+ (?:in|on|for|to) (?:this|the|our|my) \w+', r'\ball (?:our|my|your) [\w-]+',
    r'\bin (?:our|my|your) (?:\w+ )?(?:docs|records|newsletters|emails|posts|copy|code|reports|files|pages|books|replies|answers|messages|commits|summaries|letters|listings|scripts|chapters|drafts)\b',
    r'\bi(?:\'d| would)? (?:want|need|like|prefer) (?:all|every|any|each|everything)\b',
    r'\b(?:keep|make|have) (?:your|the|all) (?:answers|replies|messages|responses|explanations|summaries|updates|commits|commit messages|emails)\b',
    r'\b(?:answer|reply|respond|talk|speak|explain|write)(?: to)?(?: me| us| it| things| everything| back)? in (?:plain|simple|short|proper|british|american|english|dutch|german|french|spanish|italian|portuguese|maltese|polish|swedish)\b',
    r'\b(?:of|on|in|at|to|with|under|above|after|before|between) (?:all|every|each) (?:of )?(?:the |our |my |your |outgoing |new )?(?!of\b)[\w-]+',
    r'\bthroughout\b', r'\b(?:right|all the way) through (?:the|this|our|my)\b', r'\bfrom (?:start|beginning) to (?:finish|end)\b',
)), re.I)
# The same words for one big job: "check every link", "a list of every screen".
_ONE_JOB = re.compile(r'(?:' + _LEAD + r'|^\W*(?:in|on|at|from) the [\w -]{2,40}?,? )(?:please )?(?:check|remove|delete|fix|find|rename|replace|convert|list|count|look|go|sort|translate|compare|clean|clear|resize|crop|review|read|merge|move|tag|'
                      r'highlight|undo|revert|swap|print|send|download|export|import|give|show|tell|get|redo|rewrite|update|change|try|run|pull|collect|gather|draft|create|need)\b'
                      r'|\b(?:list|count|copy|table|number|overview|summary|total) of (?:all|every|each)\b|\bi need (?:a|the|all)\b', re.I)
_NOT_TO = re.compile(r'\b(?:don\'?t|dont|do not|never|no|not|avoid|without)\b', re.I)
# "when you do my books, flag ...": a habit, not "when you're done".
_WHEN = re.compile(r'\b(?:when|if|before|after)(?: ?ever)? ' + _WE + r'(?:\'re| are|\'ll| will)?(?: ever)? (?!done\b|finish|ready\b|wanna\b|gonna\b|gna\b|going to\b|would\b|should\b|still\b|already\b|know\b|mean\b|agree\b|feel\b|have (?:a|the|time|some|any|to)\b|get (?:a|the|round|back|to it|home|there|in)\b|'
                   r'got\b|can\b|could\b|free\b|think\b|want\b|like\b|need\b|launch|go(?:ing)? live|meet|met\b|spoke|talked|went\b|were\b|was\b|had\b|did\b|see\b|saw\b|said\b|\w+ed\b|do(?:n\'t)? (?:it|that|this)\b)\w+'
                   r'|\b(?:when|if) i (?:don\'?t|do not|forget|ask|say|give|send|tell|paste|upload|mention|share|leave|write)\b(?! (?:you )?(?:this|that|it)\b)', re.I)
_HERE = (r'(?:\b(?:for|on|in|with|throughout) this (?:whole |entire )?(?:project|repo(?:sitory)?|site|website|shop|store|app|workbook|spreadsheet|codebase|service|brand|catalog(?:ue)?|series|book|'
         r'account|company|client|team|job|build|ledger|novel|thesis|channel|newsletter|plugin|game|blog)\b'
         r'|\b(?:for|on|in|throughout) (?:the|our|my) (?:whole |entire )?(?:project|repo(?:sitory)?|codebase|accounts|books)\b)')
# "In this project, put tests beside the code" is a habit; "put it in this project" is one job.
_PLACE = re.compile(r'^\W*(?:\w+\W+){0,3}' + _HERE + r'|\b(?:use|keep|follow|stick|write|name|call|prefer|avoid|treat|spell|format|respect|speak|reply|answer|stay)\b.*' + _HERE, re.I)
_PLACE_ANY = re.compile(_HERE, re.I)

# It asks for something: a plain order first, then the softer ways.
_ORDER = re.compile('|'.join((
    _LEAD + r'(?:' + _VERBS + r')\b(?! (?:is|was|are|were|has|had)\b)',
    r'^\W*(?:\w+\W+){0,3}(?:for|when|whenever|if|before|after|with|on|in|any ?time|every time|each time|next time|whatever)\b[^,.;]{2,80}? ' + _NOT_TOLD + r'(?:' + _VERBS + r')\b',
    r'^\W*(?:\w+\W+){0,3}(?:for|when|whenever|if|before|after|any ?time|every time|each time|next time|whatever|no matter)\b[^.;]{2,90}?, ?(?:please |just |also )?' + _DO,
    r'\b(?:please|pls|plz)\b', r'\b(?:do not|don\'?t|dont|do n\'t) (?:ever )?(?!know|think|mind|worry|care|see|understand|get it)[a-z]+', r'\b(?:make|be) sure\b', r'\bensure\b',
    r'\bi(?:\'d| would)? (?:want|need|like|prefer|rather|expect) (?:you|it if you|if you)\b', r'\b(?:let\'?s|let us|lets)\b', r'\bassume\b',
)), re.I)
_ASKS = re.compile('|'.join((
    r'\bi(?:\'d| would)? (?:want|need|like|prefer|rather|expect|insist)\b', r'\bi(?:\'d| would) (?:like|prefer|rather|love|appreciate)\b',
    r'\bi (?:really )?(?:hate|don\'?t like|can\'?t stand|love|like) (?:it )?when you\b', r'\bi (?:always|never) want\b',
    r'\b(?:should|must|needs? (?:to|a|an|the|its|their)|has to|have to|ought to|shall|mustn\'?t|shouldn\'?t|can\'?t|cannot|may not)\b',
    r'^\W*(?:(?:and|also|oh|so|btw)\W+)*no (?!problem|worries|idea|need|rush|one|way|thanks|doubt|wonder|luck|chance|matter|longer|i\b|it\b|that\b|the\b|we\b|you\b|he\b|she\b|they\b|not\b)[\w-]+',
    r'\bno [\w-]+(?: [\w-]+){0,4} (?:in|on|for|please)\b',
    r'\b(?:our|my|the|your) (?:new )?(?:default|standard|convention|policy|preference|rule|usual|normal|house|preferred)\b.*\b(?:is|are|will be)\b',
    r'\bthat\'?s how (?:i|we) (?:want|like|do)\b', r'\bthat goes for\b', r'\bsame (?:goes|deal|for|with)\b', r'\bstick(?:ing)? (?:with|to)\b',
    r'\bonly ever\b', r'\bno\b.*\bever\b', r'\b' + _EVERY + r' (?:[\w-]+ ){1,6}(?:gets?|goes?|go) (?:a|an|the|in|into|to|on|first|last|its|their)\b', r'\b' + _EVERY + r' [\w -]{2,40}? to (?:be|go|have|use|start|end|come|stay)\b', r'\bwe (?:always|never|only|don\'?t|do not) (?:' + _VERBS + r')\b',
)), re.I)
# What somebody must do who is not the AI: "from now on I shall deal with it myself".
_SOMEBODY = re.compile(r'\b(?:i|he|she|they)(?:\'ll| will)? (?:shall|should|must|needs? to|ha(?:ve|s) to|ought to|can\'?t|cannot|may not)\b', re.I)
# Said by its form alone: no second sign needed.
_BY_ITSELF = re.compile('|'.join((
    r'^\W*(?:(?:and|also|oh|so|btw|please)\W+)*no more\b(?! (?:questions?|money|time|than|for|today|from)\b)', r'\bno more \w+ing\b', r'^\W*(?:(?:and|also|oh|so|btw)\W+)*no (?!thing|bring)\w{3,}ing\b',
    _LEAD + r'stop (?!it\b|by\b|the\b|that\b|this\b|for\b|during\b|sharing the\b)\w+ing\b', _LEAD + r'(?:let\'?s |lets )?stick (?:with|to) ',
    r'\bi prefer(?: it)?(?: if| that| when)? (?:you|we) \w+', r'\bi (?:really )?(?:hate|don\'?t like|can\'?t stand|love|like) (?:it )?when you\b',
    r'\bi (?:don\'?t|never) want you (?:to|\w+ing)\b', r'\bstay(?:ing)? away from\b', r'\bas the source of truth\b', r'\bfor future reference\b',
    r'\b(?:one|another|a|the) (?:thing|rule|request|note|preference|principle)[^.!?]{0,60}\bfor (?:the rest of|the whole|whenever|this whole|all|our|every|any|everything)\b',
    r'\b(?:carry|keep|use|apply|follow|do) (?:that|this|it|the same)(?: \w+)? (?:through|throughout|across|everywhere|for everything|from here|in the rest|for the rest)\b',
    r'\b(?:when|if) i (?:say|write|type|mention|talk about) .{2,60} (?:i mean|means)\b', r'\bif i say .{2,60} i mean\b',
    r'\b(?:put|write|note|save|keep|take) (?:that|this|it) (?:down )?as (?:a|our|the|my) (?:\w+ )?(?:rule|standard|preference|default)\b',
    r'\b(?:remember|note) (?:this |that |it )?(?:for (?:next|future|later|all|the future)|from now on|going forward|in future)\b',
    r'\b(?:that|this|same|it) (?:goes|applies|holds|counts) (?:for|to) (?:the (?:whole|entire|rest)|this whole|all|any|every|everything|anything|each)\b',
)), re.I)

# Only this once, only now, or about something else.
_ONCE = re.compile('|'.join((
    r'\bjust (?:this|the) (?:once|time|one)\b', r'\bthis (?:once|time)\b(?! on)', r'\bfor (?:now|the moment|the time being|today|tonight|tomorrow|this one)\b',
    r'\bat the moment\b', r'\bfor the next \w+ only\b', r'\bfor this [\w\' -]{1,25} only\b', r'\bonly this\b', r'\bstill (?:waiting|working|looking|thinking|trying|testing|deciding|checking|missing|using)\b', r'\bi(?:\'ve| have)? (?:just |already )?told (?:the|my|our|him|her|them)\b',
    r'\bin my (?:country|town|village|family|language|day|old)\b',
    r'\b(?:but|just|only) not (?:yet|now)\b', r'\bnot yet\b', r'\byet[.!]?$|\byet,', r'\bjust curious\b', r'\bused to\b', r'\bon th(?:is|at) (?:list|poster|banner|page today)\b',
    r'\b(?:in|on|with) this one\W*$', r'\bmake it so\b', r'\b(?:the|this|that) (?:first|last|only|second|third) time\b', r'\bnever ?mind\b', r'\b(?:as|like) (?:always|ever)\b', r'\bi thought\b', r'\bwonder(?:ing)? (?:if|whether|why)\b',
)), re.I)
# One thing, a day or an hour: that is one job, unless the sentence goes on with "from now on" or "every week".
_ONE_TIME = re.compile('|'.join((
    r'\bthis (?:particular|one)\b', r'\bwhile you\'?re\b', r'\byesterday\b',
    r'\b(?:until|by|before|at) (?:\d{1,2}(?::\d\d)? ?(?:am|pm)|\d{1,2}:\d\d|noon|midnight|monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|tonight)\b',
    r'\b(?:this|next|last) (?:afternoon|morning|evening|week|weekend|month|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b(?! on)',
    r'(?<!from )(?<!as of )(?<!starting )\btoday\b(?! on)', r'\btonight\b', r'\btomorrow\b', r'\bright now\b',
)), re.I)
# A question, also without its mark: "does it need to stay plugged in from now on".
_QUESTION = re.compile(r'^\W*(?:(?:and|so|but|hey|ok|okay|also|btw)\W+)*(?:(?:does|did|is|are|was|were|has|why|who|where)\b(?! (?:it )?not\b)|do (?:i|we|they|you|the(?! same| following| usual| opposite)|these|those|people)\b|'
                       r'how (?:do|does|come|is|are|can|should|many|much|long|often)\b|what(?:\'s| is| are| does| do| happens)\b|when(?:\'s| is| are| does| do| did| will)\b)', re.I)
_ASKED = re.compile(r'^\W*(?:(?:and|also|oh|ok|okay|so|but|hey|then|please)\W+)*(?:can|could|would|will) (?:you|we|u)\b|\b(?:can|could|would|will) (?:you|we)(?: please| also| just)? (?:always|make|keep|get|start|stop|add|put|use|'
                    r'leave|show|send|give|ask|tell|write|name|save|check|run)\b|\bplease\b', re.I)
# A sentence that points back to the one before it, and one that the next sentence belongs to.
_POINTS = re.compile(r'^\W*(?:(?:and|also|oh)\W+)?(?:that(?:\'s| is| goes| applies| holds| should be)?|this(?: is| goes| applies| holds)|same|do the same|keep that|bear that|remember that|put that|make that|'
                     r'these|those|use these|use those|use that|use it|treat that|follow that|follow it|apply that|apply it|do that|do it like that)\b', re.I)

_FIRST = re.compile(r'[\s,:;–—-]*(?:please |just |also |only |we |we all |you |let\'s )*(?:(?:' + _VERBS + r')\b|(?<=,) ?' + _DO + r')', re.I)

# The plain "from now on" of other languages; nothing else is asked of those sentences.
_ELSEWHERE = re.compile('|'.join((
    r'\bab (?:jetzt|sofort|heute)\b', r'\bin zukunft\b', r'\bvon (?:jetzt|nun) an\b', r'\bk[üu]nftig\b', r'\bà partir (?:de maintenant|d\'aujourd\'hui)\b', r'\bdésormais\b',
    r'\bdorénavant\b', r'\bà l\'avenir\b', r'\ba partir de (?:ahora|agora|hoy|hoje)\b', r'\bde ahora en adelante\b', r'\bde agora em diante\b', r'\ben el futuro\b',
    r'\bd\'ora in (?:poi|avanti)\b', r'\bda (?:ora|adesso|oggi) in (?:poi|avanti)\b', r'\bin futuro\b', r'\bvanaf (?:nu|vandaag)\b', r'\bvoortaan\b', r'\bin het vervolg\b',
    r'\bod teraz\b', r'\bod dziś\b', r'\bfrån och med nu\b', r'\bi fortsättningen\b', r'\bfremover\b', r'\bfra nå av\b', r'\btästä lähtien\b', r'\bminn issa\b',
    r'\bmostantól\b', r'\bde acum (?:înainte|încolo)\b', r'\bodteď\b', r'\bbundan sonra\b', r'\bс этого момента\b', r'\bотныне\b', r'\bвпредь\b', r'\bвідтепер\b', r'\bаπό εδώ και πέρα\b',
    r'从现在(?:起|开始)', r'以后(?:都|请)', r'今後は', r'これからは', r'앞으로(?:는)?',
)), re.I)


def _own_words(text):
    """The message without what was pasted, as code or as a quote; of a long one only its two ends."""
    text = _PASTED.sub('\n', str(text or '').replace('’', "'"))
    return text if len(text) <= 2 * MOST else text[:MOST] + '\n\n' + text[-MOST:]


def sentences(text):
    out = []
    for piece in _ENDS.split(_own_words(text)):
        piece = piece.strip()
        if not piece:
            continue
        if out and _SHORT_FORMS.search(out[-1]):
            out[-1] += ' ' + piece
        else:
            out.append(piece)
    return out


def sign(sentence):
    """How surely one sentence is a standing instruction: 0 not, 2 probably, 3 yes."""
    said = _QUOTED.sub(' x ', sentence)
    said = re.sub(r'^\W*(?:[-*•]|\d+[.)])\s+', '', said).strip()
    if len(said) < 8 or len(said) > 700:
        return 0
    if _ELSEWHERE.search(said):
        return 2
    asked = bool(_ASKED.search(said))
    question = said.rstrip(' )"\'').endswith('?') or bool(_QUESTION.search(said))
    if question and not asked or _ONCE.search(said):
        return 0
    order = bool(_ORDER.search(said))
    later = _OUTRIGHT.search(said) or order and _EVERY_TIME.search(said)
    outright = bool(later or _ALWAYS.search(said) or _ALWAYS_SHOULD.search(said))
    asks = order or bool(_ASKS.search(_SOMEBODY.sub(' ', said)) or later and _FIRST.match(said[later.end():]))
    if _BY_ITSELF.search(said) or outright and asks:
        return 3
    if question or not asks or _ONE_TIME.search(said):
        return 0           # a question about "every page" is one job; only "always" makes it more
    if _WHEN.search(said) or _PLACE.search(said) or _PLACE_ANY.search(said) and _NOT_TO.search(said):
        return 2
    return 2 if _EACH.search(said) and (_NOT_TO.search(said) or not _ONE_JOB.search(said)) else 0


def standing(text):
    """The words of a message that sound like a standing instruction (one sentence, or two when the second of them
    points back to the first: "That goes for the whole site."), or None."""
    said = sentences(text)
    best, place = 0, None
    for at, sentence in enumerate(said):
        weight = sign(sentence)
        if weight > best:
            best, place = weight, at
    if place is None or best < 2:
        return None
    found = said[place]
    if place and _POINTS.search(found):
        found = said[place - 1] + ' ' + found
    elif place + 1 < len(said) and _POINTS.search(said[place + 1]) and not said[place + 1].endswith('?'):
        found += ' ' + said[place + 1]
    found = ' '.join(found.split())
    return found if len(found) <= LONGEST_QUOTE else found[:LONGEST_QUOTE - 1].rsplit(' ', 1)[0] + '…'


def note(text):
    """What the chat reads along with such a message, or None."""
    found = standing(text)
    if not found:
        return None
    return ('PROJECT MEMORY RULE? This part of the message sounds like a standing instruction: “' + found + '”. If the person '
            'means it for later work too, save it as a rule that waits for their OK: add "remember": [{"kind": "constraint", '
            '"summary": "<the rule in one clear sentence>"}] to your next memory_checkpoint_task call, and make that call '
            'before you end your turn. Already saved, or meant for this task only: do nothing.')
