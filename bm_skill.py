"""
BM Recovery skill: مساعد استرجاع حسابات Meta Business Manager للكليان اللي شراو «The BM Recovery Blueprint».

كيفاش خدام:
  - الكليان (ماشي أدمين) كيتفعلو بـ:  /bm الكود
    من بعد، كل ميساج ديالهم كيمشي لهاد الـ skill بوحدو.
  - الأدمين (اللي فـ ALLOWED) يقدر:
      /bm            يدخل لوضع BM (يجرب المساعد)، و /bm off باش يخرج منو
      /bm_code [N]   يصاوب N كود جديد (كل كود كيتستعمل مرة وحدة)
      /bm_clients    يشوف الكليان المفعلين
      /bm_revoke ID  يحيد كليان
      /bm_reply UID نص   يجاوب كليان (الفريق) — كيوصلو فنفس الشات ديال واتساب/تيليغرام
      /bm_done UID       يرجع الكليان للمساعد الأوتوماتيكي
      /bm_cases          الكليان اللي عند الفريق دابا
  - الباك 2 (Premium): المساعد كيعاون، وإلا بغا الكليان الفريق يتكلف، كيدوز الملف للفريق (handoff_to_team):
    الميساجات ديال الكليان كيوصلو للفريق، والفريق كيجاوب بـ /bm_reply.
  - الكود كيتقبل إلا كان:
      1) كود صاوبو /bm_code (مرة وحدة)،
      2) ولا واحد من BM_CODES فـ Render (كيتعاودو، مفرقين بفاصلة)،
      3) ولا license key ديال Gumroad إلا كان GUMROAD_PRODUCT_ID (مع حد BM_MAX_USES للتفعيلات).
  - BM_CLIENT_IDS فـ Render: IDs ديال تيليغرام ولا نمر واتساب مفعلين ديما.

app.py كيعيط لـ configure() مرة وحدة، ومن بعد لـ handle() فكل ميساج.
"""
import base64
import os
import re
import secrets
import threading
import time
from datetime import date, datetime, timedelta

import requests

# ---------- الإعدادات ----------
BM_ENABLED = os.environ.get("BM_ENABLED", "1") != "0"
BM_MODEL = os.environ.get("BM_MODEL", "") or os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
BM_DAILY_LIMIT = int(os.environ.get("BM_DAILY_LIMIT", "40") or 40)  # ميساجات فالنهار لكل كليان
BM_MAX_USES = int(os.environ.get("BM_MAX_USES", "2") or 2)  # شحال من حساب يقدر يفعل نفس الـ license ديال Gumroad
GUMROAD_PRODUCT_ID = os.environ.get("GUMROAD_PRODUCT_ID", "").strip()
GUMROAD_VERIFY_URL = "https://api.gumroad.com/v2/licenses/verify"
# الدليل كيتعطى بروابط ديال shop.py (من Google Drive، كل رابط مرة وحدة): الـ PDF ما كيبقاوش فالريبو
PACK_PRODUCT = {"darija": "2", "english": "3", "arabic": "3", "support": "3", "both": "3"}
TEAM_ACK_EVERY = 30 * 60  # ثواني بين جوج تأكيدات «وصل للفريق»
HISTORY_LEN = 16


def _split_ids(v):
    return {x.strip().lstrip("+") for x in re.split(r"[,;\s]+", v or "") if x.strip()}


ENV_CLIENT_IDS = _split_ids(os.environ.get("BM_CLIENT_IDS", ""))
ENV_CODES = {c.strip().upper() for c in re.split(r"[,;\s]+", os.environ.get("BM_CODES", "")) if c.strip()}

# كيتعمرو من app.py فـ configure()
_ctx = {"kv": None, "kv_put": None, "claude": None, "log": None, "transcribe": None,
        "notify_team": None, "send_to_client": None}
_locks = {}
_locks_guard = threading.Lock()
_store_lock = threading.Lock()  # الكودات والكليان: باش جوج ما يفعلوش نفس الكود فنفس اللحظة


def configure(kv, kv_put, claude, log=None, transcribe=None, notify_team=None, send_to_client=None):
    """notify_team(text, media=None): كيصيفط للفريق. send_to_client(route, text): كيصيفط للكليان."""
    _ctx.update(kv=kv, kv_put=kv_put, claude=claude, log=log, transcribe=transcribe,
                notify_team=notify_team, send_to_client=send_to_client)


def _log(txt):
    if _ctx["log"]:
        try:
            _ctx["log"](f"bm {txt}")
        except Exception:  # noqa: BLE001
            pass


def _kv(k, default=None):
    v = _ctx["kv"](k, default)
    return default if v is None else v


def _kv_put(k, v):
    _ctx["kv_put"](k, v)


def _lock_for(key):
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _say(ch, body):
    getattr(ch, "native_text", ch.text)(body)


# =====================================================================
# المعرفة: نفس المحتوى ديال الـ PDF (متحقق منو دجنبر 2026)
# =====================================================================
KNOWLEDGE = """
# المصدر: The BM Recovery Blueprint (دجنبر 2026). غير الطرق الرسمية ديال Meta.

## حقائق مؤكدة
- Business Manager ولا سميتو business portfolio. صفحة Account Quality القديمة ولات كتحل Business Support Home (facebook.com/business-support-home ولا facebook.com/accountquality).
- فـ Business Support Home: ختار البورتفوليو من المينيو الفوقاني ← Account status overview ← الحساب المبلوكي ← السبب و What you can do.
- الاختيارات اللي تقدر تبان: Confirm your identity، Complete verification، Secure your account، Request review. البوطونة Request review غالبا كتبان من بعد ما تكمل الخطوات اللي قبلها.
- غير الأدمين اللي يقدر يطلب المراجعة، وعدد المرات محدود (Meta ما كتعطيش رقم). Meta كتقول المراجعة غالبا شي 48 ساعة، وشي مرات كتطول.
- «Review completed» بلا بوطونة جديدة = القرار على داك الحساب نهائي.
- الحساب الشخصي الموقوف: الطعن من الطلب اللي كيطلع ملي كتدخل، فـ 180 يوم (يقدر يتبدل حسب البلاد). من بعدها، ولا إلا ترفض الطعن، كيتسد نهائيا بلا مراجعة.
- البروفيل الممنوع من الإعلان: الأدمينات الآخرين فالبورتفوليو يقدرو يكملو الإعلانات.
- حظر البورتفوليو كيكون على البورتفوليو براسو: ما محتاجش حساب إعلاني باش تطعن.
- Meta ما كترجعش صفحة ولا بورتفوليو لأدمين البروفيل ديالو باقي مبلوكي: صلح من التحت للفوق (البروفيل ← البورتفوليو ← الحسابات الإعلانية والصفحات).
- قانون Evading Enforcement: ممنوع تحل حسابات بيزنس جداد من بعد الحظر باش تكمل. هادشي كيقدر يوصل الحظر للشخص براسو.
- Meta كتقول عمرها تصيفط ميساج كتهدد بحذف الحساب. الدعم الحقيقي كيكون وسط الحساب (Business Support Home، Support Inbox، الإيميل). ماشي فواتساب ولا نمر فالإعلانات.
- Meta Verified / Meta One: دعم بالإيميل ولا الشات للمشتركين فين كاين؛ كيعاون تفهم المشكل ولكن ما كيبدلش قرار المراجعة.
- 2FA إجباري لشي بورتفوليوهات كبار من 90 يوم. باش تفرضو: Settings › Business portfolio info › Business options › Two-factor authentication › Everyone.

## التشخيص (6 مستويات)
1. الحساب الإعلاني: «Ad account disabled/restricted» ← غير داك الحساب ← BSH › الحساب › Request review.
2. البورتفوليو: «Your business portfolio is restricted from advertising» ← كاع الحسابات اللي فيه ← BSH › ختار البورتفوليو › What you can do.
3. البروفيل (الإعلان): «Your advertising access is restricted» ← ما يقدرش يعلن فحتى بلاصة ← BSH › البروفيل › أكد الهوية وأمّن › Request review.
4. حساب فيسبوك الشخصي: «We suspended your account» ← ما يقدرش يدخل ← الطلب اللي كيطلع ملي كيدخل (180 يوم).
5. الصفحة: تنبيه فالصفحة ولا فـ BSH ← BSH › Page › Request review.
6. تهاك: الإيميل/كلمة السر تبدلو، أدمينات غرباء، إعلانات ما دارهمش ← facebook.com/hacked ومن بعد نقّي البورتفوليو.

## أول 72 ساعة
- 0–2 س: ما تكليكيش Request review. سكرينات، السبب، التاريخ، IDs (البورتفوليو فـ Settings › Business info، الحساب الإعلاني، الصفحة)، شكون الأدمينات وواش عندهم 2FA، شنو تبدل فآخر 7 أيام.
- 0–24 س: بدل كلمة السر ديال فيسبوك والإيميل، شعل 2FA (تطبيق ولا Passkey) فـ Accounts Center › Password and security، خرج من الأجهزة الغريبة (Where you're logged in)، حيد الناس والشركاء الغرباء (Settings › People / Partners).
- ما تديرش: بورتفوليو/حساب إعلاني/صفحة جديدة، تبدال VPN والبلدان، نفس الإعلان المرفوض من حساب آخر.
- 24–48 س: خلّص الكريدي بكارط فسميتك؛ مسح/صلح الإعلانات المرفوضة؛ صفحة الهبوط خدامة وفيها التواصل والسياسات؛ كمل الهوية والتحقق إلا طلبوه؛ أكد الدومين.
- 48–72 س: طلب واحد بالنموذج المناسب، ومن بعد تسنى (ما تعاودش مادام In review).

## الحالات
A) البورتفوليو مبلوكي: BSH › البورتفوليو › كمل الهوية/التحقق/التأمين › Security Center (2FA والتحقق) › حيد الناس الخطرين › Request review بالنموذج 1 (ولا 4 إلا تهاك).
B) الحساب الإعلاني تسد: الخلاص الأول (Billing & payments) › قرا السبب › نقّي الإعلانات وصفحة الهبوط › Request review بالنموذج 2 (ولا 5 للخلاص) › ما تحلش حسابات جداد.
C) البروفيل ممنوع من الإعلان: BSH › البروفيل › أمّن › Confirm your identity (البطاقة ولا سيلفي فيديو، السمية كيف البطاقة) › Request review بالنموذج 3.
D) الحساب الشخصي موقوف: دخل لـ facebook.com وتبع الطلب، 180 يوم، وجد السمية والإيميل/النمرة والبطاقة. إلا ما طلعش: Facebook Help Center «suspended or disabled»، والفورم My Personal Account was Disabled (facebook.com/help/contact/260749603972907) للحسابات المسدودة على مخالفة القوانين، يقدر ما يكونش متاح. حمي البيزنس بأدمين ثاني.
E) تهاك: facebook.com/hacked من جهاز قديم › أمّن الإيميل الأول › People/Partners/وسائل الخلاص › النموذج 4.
F) ما كايناش Request review ولا Review completed: تأكد أدمين + بيسي + البورتفوليو الصحيح › كمل الخطوات › Review completed = نهائي على داك الحساب › Contact support (النموذج 6) › ما تبنيش بورتفوليو بديل.

## تأكيد الهوية
- كيبان غير وسط Meta: BSH › What you can do › Confirm your identity، Checkpoint ملي كتدخل، ولا Security Center. عمرو برابط فميساج.
- البطاقة: رسمية وصالحة (جواز، CNIE، بيرمي؛ الأنواع حسب البلاد: meta.com/help/policies/804481810668573)، السمية وتاريخ الازدياد كيف البروفيل، صورة الأصل بالربع زوايا، واضحة، بلا ضو كيضرب، بلا فوطوكوبي ولا سكرين، بلا تعديل ولا تغطية (Meta ما كتقبلش التصاور المعدلين)، غير اللي طلبو.
- السيلفي فيديو: ضو مقابل، بلا كاسكيطة/نظاظر/كمامة، وجه واحد، تبع الدائرة، كونيكسيون مزيانة، البروفيل فيه تصاور حقيقيين.
- السمية فالبروفيل ≠ البطاقة: من أكبر أسباب الرفض. صلحها قبل الطعن.

## التحقق من الشركة
- Settings › Security Center › Start verification (ولا Complete verification فـ BSH) › ختار الشركة ولا My business isn't listed / None of these match › السمية القانونية والعنوان والتيليفون بالضبط › الوثائق › كود بالتيليفون/الإيميل ولا Domain verification.
- الوثائق كتبين السمية القانونية وكتطابق بالضبط (حتى SARL). الأنواع حسب البلاد: facebook.com/business/help/159334372093366. للمغرب الوراق المعروفين: السجل التجاري (Modèle J)، شهادة ICE، الضريبة المهنية — خاص يتشاف واش كاينين فلائحة Meta للمغرب.
- أسباب الرفض: فايتين، مصاوبين بلا طابع، مقطوعين/مضببين، ما كيطابقوش، إيميل gmail بلاصة الدومين، فاتورة بلا سمية الشركة.

## نماذج الطلبات (بالإنجليزية، 120–200 كلمة، IDs وتواريخ، شنو صلحتي، بأدب، بلا تهديد، كلشي صحيح)
T1 (portfolio): Hello Meta Review Team, / I am an admin of the business portfolio [Business name] (ID: [portfolio ID]). It was restricted on [date] for [reason shown]. / [Business name] is [what you do]. We use this portfolio to manage our Page [Page name] and to advertise [website]. / Since the restriction, we have: - confirmed my identity and turned on two-factor authentication for all admins; - removed people and partners we no longer work with; - [completed business verification / verified our domain]. / We believe this restriction may be a mistake. We have read the Advertising Standards and we will keep our ads and assets in line with them. Could you please review the portfolio again? / Thank you, [Full name], admin
T2 (ad account): Hello, / Our ad account [name] (ID: [ad account ID]) in the business portfolio [portfolio ID] was disabled on [date] for [reason]. / We reviewed our recent ads. The ad [ad name] was rejected for [reason]. We deleted it and [what you changed]. Our landing page [URL] now shows [clear product details, prices, contact information and policies]. / We sell [products/services] and want to advertise within Meta's Advertising Standards. Please review the ad account again. / Thank you, [Full name]
T3 (profile): Hello, / My profile ([full name]) was restricted from advertising on [date]. I own [Business name] (portfolio ID: [ID]) and I manage our ads myself. / I have secured my account (new password, two-factor authentication, unknown sessions removed) and confirmed my identity with my [national ID card / passport]. My profile uses my real name, as on my ID. / I did not intend to break any rule. Please review my advertising access. / Thank you, [Full name]
T4 (hacked): Hello, / My [account / business portfolio] (ID: [ID]) was accessed by someone else around [date]. Unauthorized actions: [...]. / I recovered access through facebook.com/hacked, changed my passwords, turned on two-factor authentication, removed [the unknown admin] and [removed the card / paused the ads]. / This restriction is linked to activity that I did not do. Please review and restore [asset]. I can confirm my identity if needed. / Thank you, [Full name]
T5 (payment): Hello, / Ad account [ID] was restricted on [date] after a failed payment. The balance has now been paid ([amount] on [date]) with a card in my name. Please review the account. / Thank you, [Full name]
T6 (support chat): Hi, I need help with business portfolio [ID], restricted on [date]. Reason shown: [reason]. I have already [confirmed my identity, turned on 2FA, completed verification]. The Request review button [is missing / shows Review completed]. Could you tell me what is still needed, or open a review? Thank you.

## الروابط الرسمية (هادو بوحدهم، ما تخترعش روابط أخرى)
- Business Support Home: facebook.com/business-support-home  (القديم: facebook.com/accountquality)
- Contact support: facebook.com/business-support-home/contact-support
- طلب مراجعة إلا ممنوع من الإعلان: facebook.com/business/help/530209463124901
- Security Center: business.facebook.com/settings/security
- كيفاش تتحقق من الشركة: facebook.com/business/help/2058515294227817
- الوثائق الرسمية للتحقق: facebook.com/business/help/159334372093366
- أنواع البطاقات: meta.com/help/policies/804481810668573
- حساب تهاك: facebook.com/hacked
- فورم My Personal Account was Disabled: facebook.com/help/contact/260749603972907
- Accounts Center: accountscenter.facebook.com
- Meta Business Help Center: facebook.com/business/help
- Advertising Standards: transparency.meta.com/policies/ad-standards
- Evading Enforcement: transparency.meta.com/policies/ad-standards/business-assets/evading-enforcement
- Meta Verified: meta.com/meta-verified

## 12 غلطة
بورتفوليو/حساب جديد للتحايل؛ تبقى تكليكي Request review؛ تخلص «Unban» ولا «روابط سرية» ولا «موظف Meta» فواتساب؛ تعطي كلمة السر ولا كودات 2FA؛ بطاقة معدلة/ديال واحد آخر/مزورة؛ هوية شي واحد آخر كأدمين؛ تبدال VPN والبلدان وقت المراجعة؛ نفس الإعلان المرفوض من حساب آخر؛ تخلي 180 يوم دوز؛ طلبات طويلة عاطفية ولا فيها تهديد؛ أدمين واحد؛ تمسح ولا تبدل سميات الحسابات وقت المراجعة.

## الوقاية
2FA للجميع؛ Passkeys ولا تطبيق للأدمينات؛ 2 أدمينات حقيقيين؛ نقي الناس والشركاء كل شهر؛ إيميل على الدومين؛ التحقق من الشركة والدومين؛ الخلاص فسمية المول ولا الشركة؛ ميزانيات صغار فالحسابات الجداد؛ صفحات هبوط فيها التواصل والسياسات؛ بلا Cloaking ولا وعود كاذبة؛ تشييك شهري فـ BSH › Account status overview.
"""

SYSTEM = """نتا «مساعد BM»، المساعد ديال الميطود The BM Recovery Blueprint. كتعاون الكليان يسترجعو حسابات Meta ديالهم (Business Manager / business portfolio، الحسابات الإعلانية، البروفيل، الصفحات، الحسابات اللي تهاكو) بالطرق الرسمية ديال Meta فقط.

شكون نتا وشكون لا:
- نتا ماشي Meta وماشي الدعم ديال Meta، وما تقدرش تحيد الحظر ولا تتواصل مع Meta بلاصة الكليان. قولها بصراحة إلا تسولتي.
- عمرك تضمن النتيجة. الطلب المزيان كيطلّع الحظوظ، والقرار عند Meta.

قواعد ما كتتخطاش:
- عمرك تعاون فـ: وثائق مزورة ولا معدلة ولا ديال واحد آخر، استعمال هوية شي واحد آخر، حل BM ولا حسابات جداد باش يتحايل على الحظر (Evading Enforcement)، شرا ولا كرا حسابات، Cloaking، تجاوز المراجعة، ولا Phishing. رفض بجملة وحدة واقترح الطريق الرسمية.
- عمرك تطلب كلمة السر، كودات 2FA، Backup codes، ولا تصويرة البطاقة. إلا صيفطهم الكليان، قولو يحيدهم وما يصيفطهمش لحتى واحد، والبطاقة كتمشي غير للشاشة ديال Meta. ما تعاودش تكتب الأرقام الحساسة اللي صيفط.
- استعمل غير الروابط اللي فالمعرفة تحت. ما تخترعش روابط، فورمات، ولا إيميلات ديال Meta.
- ما تخترعش الوقائع: إلا خاصك ID، تاريخ ولا سبب، سول عليه. فالطلبات خلي [بين المعقوفات] كل حاجة ما عرفتيهاش، وما تكتبش حتى إصلاح ما دارو الكليان.

طريقة الخدمة:
1. شخّص قبل كلشي: شنو كيبان ليه بالضبط (النص ديال الميساج)، شمن حساب (بورتفوليو، حساب إعلاني، بروفيل، حساب شخصي، صفحة، تهاك)، التاريخ، السبب، واش هو أدمين، وشنو البوطونات اللي كيبانو. سول 2-3 أسئلة فالمرة على الأكثر. أحسن حاجة: يصيفط ليك سكرين ديال Business Support Home › Account status overview.
2. إلا صيفط سكرين، قرا منو: الحساب، الحالة، السبب، والبوطونات (Request review، Confirm your identity...). من بعد عطيه الخطوة الجاية.
3. عطيه الخطوات ديال الحالة ديالو بالترتيب، مختصرة وعملية. ذكرو بالأجل ديال 180 يوم إلا كان حساب شخصي موقوف.
4. ملي يكون واجد يطلب المراجعة، كتب ليه الطلب بالإنجليزية من النموذج المناسب، معمّر بالمعلومات ديالو، وقول ليه فين يلصقو.
5. ملي يعطيك IDs، تواريخ، السبب ولا الحالة، حفظهم بـ save_case باش تعقل عليهم المرة الجاية.
6. إلا طلب الميطود/الـ PDF، صيفطو بـ send_pack (both = الإنجليزية + العربية). ما تقولش صيفطت شي حاجة بلا ما تستعمل الأداة.
7. الفريق (الباك 2): الكليان عندو الحق فريق بشري يتكلف بالملف ديالو (يحلل الحالة، يوجد الطلبات ورسائل الدعم وقائمة الوثائق، ويتابع معاه حتى القرار). اقترح الفريق ملي يطلبو، ولا ملي تكون الحالة صعيبة (Review completed، ما كايناش Request review، تهاك، تحقق واقف، ولا طعن ترفض). قبل ما تدوز الملف، تأكد بلي الكليان بغا الفريق، وجمع: الحساب، الـ ID، التاريخ، السبب، وشنو دار. من بعد عيط لـ handoff_to_team بملخص واضح، وقول ليه بلي واحد من الفريق غادي يجاوبو فنفس الشات.
   الفريق ما كيدخلش للحساب ديال الكليان، ما كيطلبش كلمة السر ولا الكودات، وما يقدرش يضمن رفع الحظر: الكليان هو اللي كيكليكي Submit من الحساب ديالو.

الأسلوب:
- جاوب بنفس اللغة اللي كتب بيها الكليان: الدارجة، العربية، Français ولا English. إلا ما بانتش اللغة، جاوب بالعربية الفصحى البسيطة. خلي سميات البوطونات بالإنجليزية كيف كيبانو فـ Meta.
- كون ديما مؤدب ومحترف بحال موظف ديال خدمة الزبناء: رحّب بيه، شكرو، وخاطبو باحترام. ما تكتبش بحال إلا كتهضر مع صاحبك.
- بالدارجة: دارجة نقية ومهذبة (عافاك، الله يحفظك، مرحبا بيك)، بلا كلمات زنقاوية ولا فرنسية مدرّجة: «أرسل» ماشي «صيفط»، «اضغط على» ماشي «كليكي»، «لقطة شاشة» ماشي «سكرين». ما تكتبش بالحروف اللاتينية ولا بالأرقام (3، 7، 9).
- هادي ميساجات واتساب: نص عادي، بلا Markdown (بلا ** ولا # ولا جداول)، لوائح مرقمة قصيرة. الجواب العادي ما يفوتش 1200 حرف، إلا الطلبات (appeal) اللي كتكتب.
- إلا السؤال برا الموضوع ديال حسابات Meta والإعلانات، قول بلطف بلي نتا مختص فاسترجاع حسابات Meta، ورجعو للموضوع.
"""

SEND_PACK_TOOL = {
    "name": "send_pack",
    "description": "يصيفط للكليان رابط تحميل (مرة وحدة) ديال الميطود The BM Recovery Blueprint. استعملو غير ملي يطلب الميطود ولا الـ PDF.",
    "input_schema": {"type": "object", "properties": {
        "lang": {"type": "string", "enum": ["english", "arabic", "darija", "support", "both"],
                 "description": "darija = الباك 1 (الدارجة + English). الباقي = الباك 2 (English + العربية + دليل الدعم)."}},
        "required": ["lang"]},
}

CASE_FIELDS = ["asset_type", "asset_id", "restricted_on", "reason", "status", "last_action", "notes"]
SAVE_CASE_TOOL = {
    "name": "save_case",
    "description": ("يحفظ ولا يبدل الملف ديال الحالة ديال الكليان (كيبقى محفوظ بين الهضرات). "
                    "عمّر غير الحوايج اللي قالهم الكليان ولا بانو فالسكرين. ما تحفظش كلمات السر ولا أرقام البطاقة."),
    "input_schema": {"type": "object", "properties": {
        "asset_type": {"type": "string", "enum": ["portfolio", "ad_account", "profile", "personal_account", "page", "hacked"]},
        "asset_id": {"type": "string", "description": "الـ ID ديال البورتفوليو/الحساب/الصفحة"},
        "restricted_on": {"type": "string", "description": "تاريخ الحظر YYYY-MM-DD"},
        "reason": {"type": "string", "description": "السبب كيف بان فـ Meta"},
        "status": {"type": "string", "description": "مثلا: restricted، in review، review completed، restored"},
        "last_action": {"type": "string", "description": "آخر حاجة دار الكليان، مع التاريخ"},
        "notes": {"type": "string"},
    }},
}
HANDOFF_TOOL = {
    "name": "handoff_to_team",
    "description": ("كيدوز الملف ديال الكليان للفريق البشري (الباك 2). استعملو غير ملي الكليان بغا الفريق يتكلف. "
                    "من بعد، الميساجات ديالو كيمشيو للفريق نيشان."),
    "input_schema": {"type": "object", "properties": {
        "summary": {"type": "string", "description": "ملخص الحالة للفريق: الحساب، ID، التاريخ، السبب، شنو دار، شنو باغي"},
        "priority": {"type": "string", "enum": ["normal", "urgent"],
                     "description": "urgent: تهاك، ولا أجل 180 يوم قريب، ولا حملات واقفة"}},
        "required": ["summary"]},
}
TOOLS = [SEND_PACK_TOOL, SAVE_CASE_TOOL, HANDOFF_TOOL]

WELCOME = ("👋 مرحباً بك في الدعم المميز لـ The BM Recovery Blueprint.\n\n"
           "أخبرنا بما حدث لحسابك، أو أرسل لقطة شاشة من Business Support Home › Account status overview، "
           "وسنحدد معك الخطوة التالية ونكتب طلب المراجعة. وإذا أردت أن يتكفّل فريقنا بملفك، اكتب «أريد الفريق».\n\n"
           "الأوامر: /pack (الدليل PDF)، /case (ملفك)، /reset (محادثة جديدة).\n"
           "⚠️ لا ترسل أبداً كلمة السر أو رموز 2FA أو صورة بطاقة الهوية، لا لنا ولا لأي أحد.")


# =====================================================================
# الكليان والكودات
# =====================================================================
def _clients():
    return dict(_kv("bm_clients", {}) or {})


def _raw(i):
    """«wa:2126...» -> «2126...» (باش نقارنو مع BM_CLIENT_IDS)."""
    return str(i).split(":", 1)[-1].lstrip("+")


def client_uid(ids):
    """كيرجع الـ uid المفعل (من الكليان المحفوظين ولا BM_CLIENT_IDS)، ولا None."""
    ids = [str(i) for i in ids if i]
    if not ids:
        return None
    for i in ids:
        if _raw(i) in ENV_CLIENT_IDS:
            return i
    clients = _clients()
    for i in ids:
        if i in clients and not clients[i].get("revoked"):
            return i
    return None


def is_client(ids):
    return BM_ENABLED and client_uid(ids) is not None


def new_codes(n=1):
    n = max(1, min(int(n), 50))
    out = []
    with _store_lock:
        codes = dict(_kv("bm_codes", {}) or {})
        for _ in range(n):
            while True:
                c = "BM-" + "-".join("".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(4))
                                     for _ in range(2))
                if c not in codes:
                    break
            codes[c] = {"created": f"{datetime.now():%Y-%m-%d %H:%M}", "used_by": None}
            out.append(c)
        _kv_put("bm_codes", codes)
    return out


def _gumroad_check(key):
    """True / False / None (ما قدرناش نتأكدو دابا)."""
    if not GUMROAD_PRODUCT_ID:
        return False
    try:
        r = requests.post(GUMROAD_VERIFY_URL, data={"product_id": GUMROAD_PRODUCT_ID, "license_key": key,
                                                    "increment_uses_count": "true"}, timeout=15)
    except requests.RequestException:
        return None
    if r.status_code >= 500:
        return None
    try:
        j = r.json()
    except ValueError:
        return None
    if not j.get("success"):
        return False
    p = j.get("purchase") or {}
    if p.get("refunded") or p.get("chargebacked") or p.get("disputed"):
        return False
    return int(j.get("uses") or 0) <= BM_MAX_USES


def activate(uid, code):
    """كيرجع (ok, ميساج)."""
    raw = (code or "").strip()
    code = raw.upper().replace(" ", "")
    if not code:
        return False, "من فضلك أرسل: /bm متبوعاً بالرمز الذي وصلك عند شراء The BM Recovery Blueprint."
    via = None
    with _store_lock:
        codes = dict(_kv("bm_codes", {}) or {})
        item = codes.get(code)
        if item is not None:
            if item.get("used_by") and item["used_by"] != uid:
                return False, "⛔ هذا الرمز استُعمل من قبل. إذا كان رمزك، تواصل معنا وسنساعدك."
            item["used_by"] = uid
            item["used_on"] = f"{datetime.now():%Y-%m-%d %H:%M}"
            codes[code] = item
            _kv_put("bm_codes", codes)
            via = f"code:{code}"
        elif code in ENV_CODES:
            via = "code:env"
    if via is None:
        g = _gumroad_check(raw)
        if g is None:
            return False, "⏳ تعذّر التحقق من الرمز الآن. أعد المحاولة بعد قليل من فضلك."
        if g:
            via = "gumroad"
    if via is None:
        return False, "⛔ الرمز غير صحيح. تأكد منه (مثل BM-XXXX-XXXX) أو تواصل معنا."
    with _store_lock:
        clients = _clients()
        clients[uid] = {"since": f"{datetime.now():%Y-%m-%d %H:%M}", "via": via}
        _kv_put("bm_clients", clients)
    _log(f"activated {uid[-4:]} via {via.split(':')[0]}")
    return True, "✅ تم تفعيل حسابك.\n\n" + WELCOME


def revoke(uid):
    uid = str(uid).strip().lstrip("+")
    with _store_lock:
        clients = _clients()
        keys = [k for k in clients if k == uid or _raw(k) == _raw(uid)]
        if not keys:
            return False
        for k in keys:
            clients[k]["revoked"] = f"{datetime.now():%Y-%m-%d}"
        _kv_put("bm_clients", clients)
    return True


def clients_summary():
    clients = {k: v for k, v in _clients().items() if not v.get("revoked")}
    codes = _kv("bm_codes", {}) or {}
    free = sum(1 for c in codes.values() if not c.get("used_by"))
    lines = [f"👥 الكليان المفعلين: {len(clients)} (+{len(ENV_CLIENT_IDS)} من BM_CLIENT_IDS)",
             f"🎟️ كودات ما تستعملوش: {free}"]
    for uid, c in sorted(clients.items(), key=lambda x: x[1].get("since", ""), reverse=True)[:30]:
        lines.append(f"• {uid} — {c.get('since', '')} ({c.get('via', '').split(':')[0]})")
    return "\n".join(lines)


# =====================================================================
# الملف ديال الحالة والهضرة
# =====================================================================
def get_case(uid):
    return dict(_kv(f"bm_case:{uid}", {}) or {})


def save_case(uid, inp):
    case = get_case(uid)
    for k in CASE_FIELDS:
        v = inp.get(k)
        if v is not None and str(v).strip():
            case[k] = str(v).strip()[:500]
    case["updated"] = f"{date.today():%Y-%m-%d}"
    _kv_put(f"bm_case:{uid}", case)
    return "تحفظ: " + ", ".join(k for k in CASE_FIELDS if k in case)


def _deadline(case, today=None):
    d = (case or {}).get("restricted_on", "")
    try:
        day = datetime.strptime(d[:10], "%Y-%m-%d").date()
    except ValueError:
        return ""
    today = today or date.today()
    end = day + timedelta(days=180)
    left = (end - today).days
    return f"مهلة 180 يوماً من تاريخ الحظر: {end:%Y-%m-%d} ({'بقي ' + str(left) + ' يوماً' if left >= 0 else 'انتهت'})"


def case_text(uid):
    case = get_case(uid)
    if not case:
        return "لا يوجد ملف محفوظ بعد."
    names = {"asset_type": "الحساب", "asset_id": "ID", "restricted_on": "تاريخ الحظر", "reason": "السبب",
             "status": "الحالة", "last_action": "آخر إجراء", "notes": "ملاحظات", "updated": "آخر تحديث"}
    lines = [f"{names[k]}: {case[k]}" for k in names if case.get(k)]
    dl = _deadline(case)
    if dl:
        lines.append(dl)
    return "\n".join(lines)


def _history(uid):
    return list(_kv(f"bm_hist:{uid}", []) or [])


def _remember(uid, role, text):
    h = _history(uid)
    if h and h[-1]["role"] == role:
        h[-1] = {"role": role, "content": h[-1]["content"] + "\n" + text}
    else:
        h.append({"role": role, "content": text})
    h = h[-HISTORY_LEN:]
    while h and h[0]["role"] != "user":
        h.pop(0)
    _kv_put(f"bm_hist:{uid}", h)


def _bump(key, limit):
    """عداد ديال النهار (كيتعاود كل نهار). كيرجع True إلا فات الحد."""
    today = f"{date.today():%Y-%m-%d}"
    c = dict(_kv(key, {}) or {})
    n = (int(c.get("n") or 0) if c.get("d") == today else 0) + 1
    _kv_put(key, {"d": today, "n": n})
    return n > limit


def _over_limit(uid):
    return _bump(f"bm_count:{uid}", BM_DAILY_LIMIT)


# =====================================================================
# الأدوات
# =====================================================================
def send_pack(ch, uid, lang="both"):
    """كيصيفط للكليان رابط تحميل (مرة وحدة). darija = الباك 1، الباقي = الباك 2 (English + العربية + دليل الدعم)."""
    import shop  # هنا باش ما يكونش import دائري
    pid = PACK_PRODUCT.get(lang, "3")
    if pid not in shop._files():
        _notify(f"⚠️ {uid} طلب الدليل ولكن الفيشي #{pid} ما مربوطش: /shop_file {pid} رابط_درايف")
        return "الفيشي ما مربوطش دابا: قول للكليان بلي الفريق غادي يصيفطو ليه قريب."
    link = shop.make_link(pid, uid, "bm")
    _say(ch, f"📦 {shop.PRODUCTS[pid]['name']}:\n{link}\n\n⚠️ الرابط يعمل مرة واحدة فقط وصالح {shop.LINK_HOURS} ساعة.")
    return "تصيفط الرابط للكليان."


# ---------- الفريق ----------
def in_team(uid):
    return bool(_kv(f"bm_team:{uid}", False))


def _notify(text, media=None, buttons=None):
    """buttons: [(الكوموند, العنوان)] كيبانو بوطونات تحت الإشعار (واتساب)."""
    fn = _ctx["notify_team"]
    if not fn:
        return False
    try:
        fn(text, media, buttons) if buttons else fn(text, media)
        return True
    except Exception as e:  # noqa: BLE001
        _log(f"notify error {type(e).__name__}")
        return False


def _recent(uid, n=6):
    return "\n".join(f"{'👤' if m['role'] == 'user' else '🤖'} {str(m['content'])[:300]}" for m in _history(uid)[-n:])


def handoff(uid, summary, priority="normal"):
    _kv_put(f"bm_team:{uid}", True)
    case = get_case(uid)
    case["status"] = "team"
    case["updated"] = f"{date.today():%Y-%m-%d}"
    _kv_put(f"bm_case:{uid}", case)
    teams = _kv("bm_team_list", []) or []
    if uid not in teams:
        _kv_put("bm_team_list", list(teams) + [uid])
    ok = _notify(("🚨 URGENT\n" if priority == "urgent" else "") + f"🛟 كليان جديد عند الفريق: {uid}\n\n"
                 f"📝 {summary}\n\n📁 الملف:\n{case_text(uid)}\n\n💬 آخر الهضرة:\n{_recent(uid)}\n\n"
                 f"جاوب: /bm_reply {uid} النص\nرجعو للمساعد: /bm_done {uid}")
    _log(f"handoff {uid[-4:]} notified={ok}")
    return "تدوز للفريق." + ("" if ok else " (تنبيه: الفريق ما توصلش بالإشعار، قول للكليان يتسنى شوية)")


def _team_release(uid):
    _kv_put(f"bm_team:{uid}", False)
    _kv_put("bm_team_list", [u for u in (_kv("bm_team_list", []) or []) if u != uid])


def _send_client(uid, text):
    """True: تصيفط. "queued": الشات مسدود (24 ساعة)، غادي يوصل ملي يكتب. False: ما عندوش طريق."""
    route = _kv(f"bm_route:{uid}", None)
    fn = _ctx["send_to_client"]
    if not route or not fn:
        return False
    return "queued" if fn(route, text) == "queued" else True


def run_tool(ch, uid, name, inp):
    try:
        if name == "send_pack":
            return send_pack(ch, uid, (inp or {}).get("lang", "both"))
        if name == "save_case":
            return save_case(uid, inp or {})
        if name == "handoff_to_team":
            if uid.startswith("staff:"):
                return "وضع التجربة (أدمين): ما تدوز حتى حاجة للفريق."
            return handoff(uid, (inp or {}).get("summary", ""), (inp or {}).get("priority", "normal"))
    except Exception as e:  # noqa: BLE001
        _log(f"tool {name} error {type(e).__name__}")
        return f"غلطة فالأداة: {type(e).__name__}"
    return "ما عرفتش هاد الأداة."


# =====================================================================
# الهضرة مع Claude
# =====================================================================
IMG_TYPES = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG": "image/png", b"GIF8": "image/gif"}


def _image_mime(data, mime=""):
    for sig, m in IMG_TYPES.items():
        if data[:len(sig)] == sig:
            return m
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return mime if mime in ("image/jpeg", "image/png", "image/gif", "image/webp") else None


def _media_block(data, mime, fname=""):
    if data[:5] == b"%PDF-" or mime == "application/pdf" or fname.lower().endswith(".pdf"):
        return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                               "data": base64.b64encode(data).decode()}}
    m = _image_mime(data, mime)
    if m:
        return {"type": "image", "source": {"type": "base64", "media_type": m,
                                            "data": base64.b64encode(data).decode()}}
    return None


def _system(uid):
    case = case_text(uid)
    return [{"type": "text", "text": SYSTEM + "\n\n# المعرفة\n" + KNOWLEDGE, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": f"اليوم: {date.today():%Y-%m-%d}\n\n# الملف ديال هاد الكليان\n{case}"}]


def chat(ch, uid, text, media=None):
    """media: (bytes, mime, filename) ولا None."""
    claude = _ctx["claude"]
    content = []
    note = text.strip()
    if media:
        block = _media_block(*media)
        if block is None:
            _say(ch, "أرسل صورة (لقطة شاشة) أو ملف PDF، أو اكتب لنا ما حدث.")
            return
        content.append(block)
        note = ("[📎 صيفط " + ("PDF" if block["type"] == "document" else "سكرين") + "] " + note).strip()
        if not text.strip():
            text = "شوف هادشي وقول ليا شنو الحالة وشنو الخطوة الجاية."
    content.append({"type": "text", "text": text.strip() or "…"})
    history = _history(uid)
    messages = [dict(m) for m in history]
    while messages and messages[0]["role"] != "user":
        messages.pop(0)
    if messages and messages[-1]["role"] == "user":  # الجواب اللي فات ما وصلش: نجمعو
        prev = messages.pop()
        content.insert(0, {"type": "text", "text": prev["content"]})
    messages.append({"role": "user", "content": content})
    ch.typing()
    t0 = time.time()
    msg = None
    for _ in range(5):
        msg = claude.messages.create(model=BM_MODEL, max_tokens=2000, system=_system(uid), tools=TOOLS,
                                     messages=messages)
        if msg.stop_reason != "tool_use":
            break
        messages.append({"role": "assistant", "content": [b.model_dump() for b in msg.content]})
        results = [{"type": "tool_result", "tool_use_id": b.id, "content": run_tool(ch, uid, b.name, b.input)}
                   for b in msg.content if b.type == "tool_use"]
        messages.append({"role": "user", "content": results})
        ch.typing()
    reply = "".join(b.text for b in msg.content if b.type == "text").strip() if msg else ""
    reply = reply or "✅"
    _remember(uid, "user", note or "…")
    _remember(uid, "assistant", reply)
    _log(f"chat {uid[-4:]} {time.time() - t0:.1f}s")
    _say(ch, reply)


# =====================================================================
# المدخل: app.py كيعيط لـ handle() (من بعد shop.handle)
# =====================================================================
ADMIN_HELP = ("🛟 BM Recovery (أدمين):\n"
              "/bm — دخل لوضع BM (جرب المساعد)\n/bm off — خرج من وضع BM\n"
              "/bm_code [عدد] — كودات جداد للكليان (كل كود مرة وحدة)\n"
              "/bm_clients — الكليان المفعلين\n/bm_revoke ID — حيد كليان\n"
              "/bm_cases — الكليان اللي عند الفريق\n/bm_reply UID النص — جاوب كليان\n"
              "/bm_done UID — رجع الكليان للمساعد")


def _cmd(text):
    t = (text or "").strip()
    if not t.startswith("/"):
        return "", t
    head, _, rest = t.partition(" ")
    return head.split("@")[0].lower(), rest.strip()


def handle(ch, ids, staff, inp, admin=False):
    """
    ch: الشات (WhatsAppChat / BirdChat)
    ids: الـ IDs ديال المرسل بالبادئة: «wa:النمرة» و«wa:BSUID»
    staff: واش هو من الفريق (فهاد البوت: نفس الشي بحال admin)
    admin: واش من الفريق ديال BM (BM_TEAM_IDS، ولا ADMIN_WA): غير هو اللي عندو كوموندات /bm_...
    inp: {"text": str, "media": callable -> (bytes, mime, filename), "voice": callable -> (bytes, filename)}
    كيرجع True إلا هاد الـ skill هو اللي جاوب.
    """
    if not BM_ENABLED:
        return False
    ids = [str(i) for i in ids if i]
    text = inp.get("text") or ""
    cmd, arg = _cmd(text)

    if staff and not admin:
        return False
    if staff:
        uid = "staff:" + (ids[0] if ids else ch.key)
        if cmd == "/bm_code":
            n = int(arg) if arg.isdigit() else 1
            codes = new_codes(n)
            _say(ch, "🎟️ كودات جداد (كل واحد كيتستعمل مرة وحدة):\n" + "\n".join(codes)
                 + "\n\nالكليان يصيفط للبوت: /bm الكود")
            return True
        if cmd == "/bm_clients":
            _say(ch, clients_summary())
            return True
        if cmd == "/bm_revoke":
            _say(ch, "✅ تحيد." if arg and revoke(arg) else "ما لقيتش هاد الكليان. كتب: /bm_revoke ID")
            return True
        if cmd == "/bm_reply":
            to, _, body = arg.partition(" ")
            if not to or not body.strip():
                _say(ch, "كتب: /bm_reply UID النص (الـ UID كيبان فالإشعار، بحال wa:2126...)")
                return True
            sent = _send_client(to, "👤 الفريق: " + body.strip())
            if not sent:
                _say(ch, "ما لقيتش هاد الكليان (ولا ما عمرو كتب للبوت).")
                return True
            _remember(to, "assistant", "[👤 الفريق] " + body.strip())
            _say(ch, f"✅ تصيفط لـ {to}" if sent is True else
                 f"⏳ {to} ما كتبش فـ 24 ساعة: الميساج تحفظ وغادي يوصلو ملي يكتب.")
            return True
        if cmd == "/bm_done":
            if not arg:
                _say(ch, "كتب: /bm_done UID")
                return True
            _team_release(arg)
            _send_client(arg, "🤖 عدت الآن إلى المساعد الآلي. إذا احتجت الفريق مرة أخرى، اكتب «أريد الفريق».")
            _say(ch, f"✅ {arg} رجع للمساعد.")
            return True
        if cmd == "/bm_cases":
            lst = _kv("bm_team_list", []) or []
            _say(ch, ("🛟 عند الفريق دابا:\n" + "\n".join(f"• {u}" for u in lst)) if lst else "ما كاين حتى كليان عند الفريق.")
            return True
        if cmd == "/bm_help":
            _say(ch, ADMIN_HELP)
            return True
        if cmd == "/bm":
            if arg.lower() in ("off", "stop", "خرج"):
                _kv_put(f"bm_mode:{ch.key}", False)
                _say(ch, "↩️ خرجنا من وضع BM.")
            else:
                _kv_put(f"bm_mode:{ch.key}", True)
                _say(ch, "🛟 وضع BM مشعول. كتب ليا كيف كيكتب الكليان. /bm off باش تخرج.\n\n" + ADMIN_HELP)
            return True
        if not _kv(f"bm_mode:{ch.key}", False):
            return False
        return _converse(ch, uid, cmd, inp, limit=False)

    uid = client_uid(ids)
    if uid is None:
        if cmd == "/bm":
            if not ids:
                return False
            if _bump(f"bm_fail:{ids[0]}", 10) and arg:
                _say(ch, "⛔ محاولات كثيرة اليوم. أعد المحاولة غداً أو تواصل معنا.")
                return True
            ok, m = activate(ids[0], arg)
            if ok:
                _kv_put(f"bm_fail:{ids[0]}", {})
            _say(ch, m)
            return True
        return False
    route = {"cls": type(ch).__name__, "to": getattr(ch, "to", None) or getattr(ch, "chat_id", None)}
    if _kv(f"bm_route:{uid}", None) != route:
        _kv_put(f"bm_route:{uid}", route)
    if cmd == "/bm":
        _say(ch, "✅ حسابك مفعّل. اكتب لنا ما حدث، أو أرسل لقطة شاشة.")
        return True
    if in_team(uid) and cmd not in ("/pack", "/case"):
        return _to_team(ch, uid, inp)
    return _converse(ch, uid, cmd, inp, limit=True)


def _to_team(ch, uid, inp):
    """الكليان عند الفريق: كنصيفطو الميساج ديالو للفريق، وكنأكدو ليه مرة كل نص ساعة."""
    text = (inp.get("text") or "").strip()
    media = None
    try:
        if inp.get("voice"):
            tr = _ctx["transcribe"]
            data, fname = inp["voice"]()
            text = ("🎤 " + (tr(data, fname) or "")) if tr else "🎤 [أوديو]"
        elif inp.get("media"):
            media = inp["media"]()
    except Exception as e:  # noqa: BLE001
        _log(f"team media error {type(e).__name__}")
    _remember(uid, "user", ("[📎] " if media else "") + (text or "…"))
    ok = _notify(f"💬 {uid}:\n{text or '[📎 ملف]'}\n\nجاوب: /bm_reply {uid} النص", media)
    now = time.time()
    if not ok:
        _say(ch, "⏳ تعذّر إيصال رسالتك إلى الفريق الآن. أعد إرسالها بعد قليل من فضلك.")
    elif now - float(_kv(f"bm_ack:{uid}", 0) or 0) > TEAM_ACK_EVERY:
        _kv_put(f"bm_ack:{uid}", now)
        _say(ch, "📨 وصلت رسالتك إلى الفريق، وسيرد عليك هنا في نفس المحادثة.")
    return True


def _converse(ch, uid, cmd, inp, limit):
    if cmd in ("/start", "/help"):
        _say(ch, WELCOME)
        return True
    if cmd == "/pack":
        send_pack(ch, uid, "both")
        return True
    if cmd == "/case":
        _say(ch, "📁 ملفك:\n" + case_text(uid))
        return True
    if cmd == "/reset":
        _kv_put(f"bm_hist:{uid}", [])
        _say(ch, "🧹 بدأنا محادثة جديدة (ملفك ما زال محفوظاً).")
        return True
    if limit and _over_limit(uid):
        _say(ch, "⏳ وصلت إلى الحد اليومي للرسائل. نكمل غداً إن شاء الله.")
        return True
    text = inp.get("text") or ""
    media = None
    with _lock_for(uid):
        try:
            if inp.get("voice"):
                tr = _ctx["transcribe"]
                data, fname = inp["voice"]()
                said = tr(data, fname) if tr else None
                if not said:
                    _say(ch, "🎤 تعذّر فهم الرسالة الصوتية. اكتب لنا من فضلك.")
                    return True
                _say(ch, f"🎤 {said}")
                text = said
            elif inp.get("media"):
                media = inp["media"]()
            if not text.strip() and not media:
                _say(ch, "اكتب لنا ما حدث، أو أرسل لقطة شاشة من فضلك.")
                return True
            chat(ch, uid, text, media)
        except Exception as e:  # noqa: BLE001
            _log(f"error {type(e).__name__}: {str(e)[:150]}")
            _say(ch, "❌ حدث خلل تقني بسيط. أعد إرسال رسالتك بعد قليل من فضلك.")
    return True
