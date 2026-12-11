# RevenueCat is the sole entitlement source

RevenueCat owns paid access. The backend treats `profiles.is_pro` as a cache of the
`prettycash_pro` entitlement, not as an independent grant. The RevenueCat webhook writes the cache,
and `GET /api/v1/billing/entitlement` repairs a stale cache with a bounded on-demand read.

We removed backend-only manual grants. A manual grant let AI scans through while the native app
still showed the paywall, because the app reads RevenueCat directly. It was also invisible to
RevenueCat and could not be managed or canceled.

## Considered Options

- Keep a protected `pro_source='manual'` path. Rejected: native UI and backend would disagree.
- Repair with a cron over all profiles. Rejected: O(users) calls and work for inactive users.
- Rely on the webhook only. Rejected: one missed event leaves a paying user blocked indefinitely.

## Consequences

- Comp access must use a RevenueCat promotional entitlement.
- A cache can be wrong for up to 300 seconds.
- The entitlement endpoint can wait up to ~3.3 seconds when it repairs a stale cache.
- The scan path never calls RevenueCat.
