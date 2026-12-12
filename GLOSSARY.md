# PrettyCash Backend

The backend serves the receipt-analysis API and enforces the subscription quota. This glossary
fixes the vocabulary for subscriptions.

## Language

**User**:
A Supabase auth identity. A **User** owns one **Profile**.
_Avoid_: Account, customer

**Profile**:
The `public.profiles` row that belongs to a **User**. It stores the backend's current view of the
**Entitlement**.
_Avoid_: Account, user record

**Entitlement**:
The RevenueCat access right named `prettycash_pro`. It decides whether a **User** can use AI scans.
_Avoid_: Subscription, plan, tier

**Pro**:
The state where the **Entitlement** is active and the **Profile** has `is_pro = true`.
_Avoid_: Premium, paid, subscribed

**Entitlement Sync**:
The backend operation that reads the **Entitlement** from RevenueCat and writes it to the
**Profile**.
_Avoid_: Refresh, poll, cron

**Stale**:
A **Profile** whose `pro_synced_at` is null or older than the **TTL**.
_Avoid_: Expired, outdated

**TTL**:
The maximum age of a **Profile** before an **Entitlement Sync** repairs it. It is 300 seconds.
_Avoid_: Timeout, interval

**Webhook**:
The inbound RevenueCat event that writes the **Profile**.
_Avoid_: Callback, hook, event

**Manual Grant**:
A direct database change that sets `is_pro` without RevenueCat. It is removed and must not be used.
_Avoid_: Comp account, free Pro

**Play Store Key**:
The public RevenueCat key that starts with `goog_`. Only this prefix enables an **Entitlement
Sync**.
_Avoid_: API key, secret key
