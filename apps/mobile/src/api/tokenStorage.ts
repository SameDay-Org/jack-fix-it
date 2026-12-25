import * as SecureStore from "expo-secure-store";

// Namespaced keys. The entries stay on this device: they are not restored to another one from a
// backup, and they are readable after the first unlock so a background refresh can use them.
const REFRESH_TOKEN_KEY = "jackfixit.session.refreshToken";
// The id of the account whose sign-up flow this device has not finished (#292): next to the token
// it belongs with, in the one store the app keeps between launches.
const ONBOARDING_USER_KEY = "jackfixit.session.onboardingUserId";
// The person closed the notifications pre-prompt on this device (#334). Not account data: it
// stays across sign-outs, like the permission it is about.
const NOTIFICATIONS_PROMPT_KEY = "jackfixit.notifications.promptDismissed";
const DISMISSED = "1";
// The push token this device last sent the API, and whether an account may still hold it after a
// removal that never completed (#334). The device's, not an account's: it stays across sign-outs.
const PUSH_TOKEN_KEY = "jackfixit.notifications.pushToken";
// The account whose PUT of the push token last left this device (#769): the token is that
// account's, until another one registers it. An account id, not a secret.
const PUSH_TOKEN_OWNER_KEY = "jackfixit.notifications.pushTokenOwner";
// The saved language of the account signed in on this device (#378), for the next launch to start
// in. Not a secret, and an account's: it is removed once nobody is signed in.
const LANGUAGE_HINT_KEY = "jackfixit.session.languageHint";
// Which sign-in the stored refresh token comes from (#768): an id written with each new sign-in's
// token, so a sign-out intent names the session it ends and no other. Not a secret, and it names
// no account.
const SESSION_GENERATION_KEY = "jackfixit.session.generation";
// A logout asked for on this device that has not ended its session yet (#768): the generation of
// that session, so the next start ends it. No token copy.
const SIGN_OUT_INTENT_KEY = "jackfixit.session.signOutIntent";
// Refresh tokens the device let go of whose server sessions are not revoked yet (#804): each goes
// on the list before it leaves the device, and comes off once the server took its revoke, or
// refused it for good. A start sends what is left. As secret as the token: never logged.
const REVOCATIONS_KEY = "jackfixit.session.pendingRevocations";
/** The last revoke list that could not be parsed, its bytes kept as they were (#876). */
const UNPARSED_REVOCATIONS_KEY = "jackfixit.session.pendingRevocations.unparsed";
// The newest entries kept, so the list stays well under the keychain's size for one entry. The
// oldest goes first: a session left to the server's own expiry, as before #804.
const MAX_REVOCATIONS = 20;
const WRITE_OPTIONS: SecureStore.SecureStoreOptions = {
  keychainAccessible: SecureStore.AFTER_FIRST_UNLOCK_THIS_DEVICE_ONLY,
};

// Every operation runs in order, so a write that is still pending when a sign-out deletes the
// entry cannot land after the delete, and a guarded write decides at the moment it runs. The
// onboarding marker shares the queue, so a read of it queued ahead of the token's resolves first.
let queue: Promise<unknown> = Promise.resolve();

function serialized<T>(operation: () => Promise<T>): Promise<T> {
  const next = queue.then(operation, operation);
  queue = next.catch(() => undefined);
  return next;
}

// The sign-ins this process stored, counted as each one's write ends (#768, #798 review). A sign-out
// intent notes the count when the logout is asked: a sign-in counted before the intent's turn in the
// queue (its write was queued first) has taken the device, and the stored session is not the one
// the logout was asked in. Counted at the end of the write, not at its commit: until then the
// sign-in is not on screen, so a logout asked meanwhile is the previous session's.
let storedSignIns = 0;

// The generation of the session this process committed last, until it records a sign-out intent
// (#804, #798 review). While that session is the stored one, an intent the store cannot read
// names no stored session: an intent for it could only have been recorded here, after the
// commit, so the one on the device is older (the commit deleted it, or tried to).
let committedHere: string | null = null;

/** Whether the stored session is the one this process committed, no logout asked for it since. */
async function isCommittedHere(): Promise<boolean> {
  if (committedHere === null) return false;
  const stored = await SecureStore.getItemAsync(SESSION_GENERATION_KEY).catch(() => null);
  return stored === committedHere;
}

/** A session generation: unique per sign-in on this device. An id, not a secret. */
const newGeneration = (): string =>
  `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;

// What the revoke list could not take while it could not be read or written (#876): the tokens to
// add and those to take off, merged into it at the first step that works. Never written over an
// unread list, but under a session this process committed (#880).
let heldAdds: string[] = [];
let heldDrops = new Set<string>();
// The list as this process last read or wrote it (#880); `null` until it did, or committed a
// session of its own, which is on no list. Nothing else writes the list, so this is what is known
// of one that cannot be used any more.
let known: string[] | null = null;

function holdAdd(token: string): void {
  heldDrops.delete(token);
  if (!heldAdds.includes(token)) heldAdds = [...heldAdds, token];
}

function holdDrop(token: string): void {
  heldAdds = heldAdds.filter((item) => item !== token);
  heldDrops.add(token);
}

/** The list with what is held merged in, the oldest first. */
const merged = (tokens: string[]): string[] => [
  ...tokens.filter((token) => !heldDrops.has(token)),
  ...heldAdds.filter((token) => !tokens.includes(token)),
];

/**
 * The revoke list as stored, or `null` when it cannot be read: unknown, never empty (#876). A
 * stored list that cannot be parsed would stay unknown at every start, so its bytes move as they
 * are to a key of their own, over those of an earlier one (#880), and the list starts again from
 * what this process knows of it. When it knows nothing, the stored session counts as listed:
 * nothing can say it was not. Cut off at any step, the next read finds the same bytes and does it
 * again.
 */
async function readRevocations(): Promise<string[] | null> {
  let stored: string | null;
  try {
    stored = await SecureStore.getItemAsync(REVOCATIONS_KEY);
  } catch {
    return null;
  }
  if (stored === null) return (known = []);
  try {
    const parsed: unknown = JSON.parse(stored);
    if (Array.isArray(parsed) && parsed.every((item) => typeof item === "string" && item !== "")) {
      return (known = parsed as string[]);
    }
  } catch {
    // Not JSON: set aside below.
  }
  try {
    await SecureStore.setItemAsync(UNPARSED_REVOCATIONS_KEY, stored, WRITE_OPTIONS);
    let listed = known;
    if (listed === null) {
      const session = await SecureStore.getItemAsync(REFRESH_TOKEN_KEY);
      listed = session ? [session] : [];
    }
    await SecureStore.setItemAsync(REVOCATIONS_KEY, JSON.stringify(listed), WRITE_OPTIONS);
    return (known = listed);
  } catch {
    return null;
  }
}

/**
 * Writes the list with what is held merged in, and returns it; once written, nothing is held.
 * `read`: what the list holds, or null to write over one that could not be read (#880): it is read
 * once more, in case the store is back, and else written from what this process knows of it. Past
 * the bound the oldest entries go, said in the log without a token. A write that fails is tried
 * once more. Never throws.
 */
async function writeRevocations(read: string[] | null): Promise<string[]> {
  const stored = read ?? (await readRevocations());
  const all = merged(stored ?? known ?? []);
  const kept = all.slice(-MAX_REVOCATIONS);
  const unchanged =
    stored !== null &&
    kept.length === stored.length &&
    kept.every((token, i) => token === stored[i]);
  const write = (): Promise<void> =>
    kept.length > 0
      ? SecureStore.setItemAsync(REVOCATIONS_KEY, JSON.stringify(kept), WRITE_OPTIONS)
      : SecureStore.deleteItemAsync(REVOCATIONS_KEY);
  try {
    if (!unchanged) await write().catch(write);
    known = kept;
    heldAdds = [];
    heldDrops = new Set();
    const dropped = all.length - kept.length;
    if (dropped > 0) console.warn(`Revoke list full: oldest entries dropped (${dropped})`);
  } catch {
    // Held until a write works.
  }
  return kept;
}

/**
 * Merges what is held into the list, inside a queued step. One that cannot be read is left as it
 * is, unless `overUnread`. Best effort: never throws.
 */
async function settleRevocations(overUnread = false): Promise<void> {
  const stored = await readRevocations();
  if (stored !== null || overUnread) await writeRevocations(stored);
}

/**
 * Puts `token` on the revoke list, inside a queued step. One failed call does not keep it off, so
 * it is there before the device lets go of it (#880): a failed read is tried once more, as a write
 * is. Best effort: never throws. Resolves to whether the device was letting go of it already: on
 * the list or held for it, and not while its removal waits. `null` when the list cannot be read and
 * nothing held says: the token is only held then.
 */
async function keepToRevoke(token: string): Promise<boolean | null> {
  const stored = (await readRevocations()) ?? (await readRevocations());
  const unknown = stored === null && !heldDrops.has(token);
  const listed = merged(stored ?? []).includes(token) || (unknown ? null : false);
  holdAdd(token);
  if (stored !== null) await writeRevocations(stored);
  return listed;
}

/** Takes `token` off the revoke list, inside a queued step. Best effort: never throws. */
function dropFromRevocations(token: string): Promise<void> {
  holdDrop(token);
  return settleRevocations();
}

/**
 * For a token that leaves the device unread: a removal still waiting may be its own, and its place
 * on the list is then all that can end its session (#880). None is made: an entry too many only
 * sends a revoke twice.
 */
function forgetHeldDrops(): void {
  heldDrops = new Set();
}

/**
 * The list as it stands, with what is held written into it, so a removal that failed is not left
 * for the next start to find (#880). `null` when it cannot be read, unless `isCommittedHere`: only
 * this process could have listed the stored session since, and it knows what it listed. The list is
 * written over then, as at the commit, whose own write may have failed.
 */
async function currentRevocations(): Promise<string[] | null> {
  const stored = await readRevocations();
  if (stored === null && !(await isCommittedHere())) return null;
  return writeRevocations(stored);
}

/** Takes `token` off the device if it is the stored one, on the revoke list before it goes (#804). */
async function discardStored(token: string): Promise<void> {
  if ((await SecureStore.getItemAsync(REFRESH_TOKEN_KEY)) !== token) return;
  await keepToRevoke(token);
  await SecureStore.deleteItemAsync(REFRESH_TOKEN_KEY);
}

/** What `take` removed: the token for a best-effort server revoke, and whether the delete worked. */
export type TakenToken = { token: string | null; deleted: boolean };

/** The refresh token's only home. No token here is logged, and no other module touches the store. */
export const refreshTokenStorage = {
  read: (): Promise<string | null> => serialized(() => SecureStore.getItemAsync(REFRESH_TOKEN_KEY)),

  /**
   * Writes when `stillWanted()` holds as the write runs; resolves to whether it wrote. A
   * `newSession` (a sign-in, not a refresh) also stores its own generation, and that write commits
   * it (#768). An earlier session's sign-out intent names the stored generation, so it ends what is
   * stored until then: the earlier token while the new one is not written, the new one once it is.
   * After the commit, the intent names no stored session and goes, best effort. So a write that
   * fails or is cut off at any step never leaves the earlier token without its intent. A failed
   * commit rejects and takes the new token off the device, best effort, on the revoke list first.
   * `replaced` hears the token the new one overwrote, as soon as it is overwritten (#804): that
   * session has no copy left on the device, whatever becomes of the new one. It is on the revoke
   * list before the overwrite, and off it again if the overwrite fails, unless the device was
   * letting go of it already: that session still is (#880). An entry that could not be read may have
   * held a token: `replaced` hears null then (fail closed, #854 review), since that session lost its
   * token too. A revoke list that cannot be read is written over after the commit (#880), or every
   * later start would refuse the new session: no earlier one is left on the device to be found on it.
   */
  write: (
    token: string,
    stillWanted: () => boolean = () => true,
    newSession = false,
    replaced?: (token: string | null) => void,
  ): Promise<boolean> =>
    serialized(async () => {
      if (!stillWanted()) return false;
      let unread = false;
      const read = replaced
        ? await SecureStore.getItemAsync(REFRESH_TOKEN_KEY).catch(() => {
            unread = true;
            return null;
          })
        : null;
      const previous = read !== token ? read : null;
      const listed = previous === null || (await keepToRevoke(previous));
      try {
        await SecureStore.setItemAsync(REFRESH_TOKEN_KEY, token, WRITE_OPTIONS);
      } catch (error) {
        // A list that could not be read may name it: only what was held here is taken back.
        if (listed === null) heldAdds = heldAdds.filter((item) => item !== previous);
        else if (previous !== null && !listed) await dropFromRevocations(previous);
        throw error;
      }
      if (unread) forgetHeldDrops();
      if (previous !== null || unread) replaced?.(previous);
      if (!newSession) return true;
      const generation = newGeneration();
      try {
        await SecureStore.setItemAsync(SESSION_GENERATION_KEY, generation, WRITE_OPTIONS);
      } catch (error) {
        await keepToRevoke(token);
        await SecureStore.deleteItemAsync(REFRESH_TOKEN_KEY).catch(() => undefined);
        throw error;
      }
      committedHere = generation;
      known ??= [];
      await settleRevocations(true);
      await SecureStore.deleteItemAsync(SIGN_OUT_INTENT_KEY).catch(() => undefined);
      storedSignIns += 1;
      return true;
    }),

  clear: (): Promise<void> => serialized(() => SecureStore.deleteItemAsync(REFRESH_TOKEN_KEY)),

  /**
   * Takes `token` off the device if it is still the stored one, in one queued step (#804): what a
   * refused sign-in stored is gone before the refusal is answered, and a newer session's token is
   * left alone. On the revoke list before the delete. Never throws: a failed read or delete leaves
   * the token to the server's revoke.
   */
  discard: (token: string): Promise<void> =>
    serialized(() => discardStored(token)).catch(() => undefined),

  /**
   * After a refresh of a session the device is letting go of (#880): the server rotated `spent` to
   * `successor`. The old token goes off the device first, as in `discard`, if a failed sign-in or a
   * failed delete left it there. Then the new one takes its place on the revoke list in one write:
   * either one's revoke ends their session, so no kill leaves both to be sent. An old token that
   * could not be taken off, or not read, is on the list too: the server still honours it for a
   * while, and no start may sign in from it. Never throws.
   */
  retire: (spent: string, successor: string): Promise<void> =>
    serialized(async () => {
      const gone = await discardStored(spent).then(
        () => true,
        () => false,
      );
      if (gone) holdDrop(spent);
      else holdAdd(spent);
      holdAdd(successor);
      await settleRevocations();
    }).catch(() => undefined),

  /**
   * Reads the entry and deletes it in one queued step, so nothing reads it in between. The token
   * is on the revoke list before the delete (#804). Neither failure throws: the token still comes
   * back for the revoke, and `deleted` says what happened.
   */
  take: (): Promise<TakenToken> =>
    serialized(async () => {
      const token = await SecureStore.getItemAsync(REFRESH_TOKEN_KEY).catch(() => {
        forgetHeldDrops();
        return null;
      });
      if (token !== null) await keepToRevoke(token);
      const deleted = await SecureStore.deleteItemAsync(REFRESH_TOKEN_KEY).then(
        () => true,
        () => false,
      );
      return { token, deleted };
    }),
};

/**
 * Refresh tokens whose server sessions are to be revoked (#804): a session the device let go of
 * stays live on the server until its revoke is answered, across a kill. No token here is logged,
 * and nothing throws. What a list that cannot be read or written does not take waits in memory
 * (#876), and is lost with the app: that session is left to the server's expiry.
 */
export const revocationStorage = {
  /**
   * `null`: the list cannot be read, so the stored token's place on it is not known (#876). While
   * `isCommittedHere` it is known, and the list is written over (#880).
   */
  read: (): Promise<string[] | null> => serialized(currentRevocations).catch(() => null),
  add: (token: string): Promise<void> =>
    serialized(async () => {
      await keepToRevoke(token);
    }).catch(() => undefined),
  remove: (token: string): Promise<void> =>
    serialized(() => dropFromRevocations(token)).catch(() => undefined),
  /** Tries the list again for the tokens it could not take, if any (#880). Lists nothing new. */
  settle: (): Promise<void> =>
    serialized(async () => {
      if (heldAdds.length > 0) await settleRevocations();
    }).catch(() => undefined),
};

/** What a start finds of a logout asked for earlier (#768). */
export type SignOutIntent = "pending" | "none" | "unreadable";

/**
 * A logout asked for on this device, kept until the stored session is gone (#768), so a logout
 * the app is killed in the middle of is finished by the next start. One entry: the generation of
 * the session it ends. Nothing here is logged, and nothing throws.
 */
export const signOutIntentStorage = {
  /**
   * Records that the session on the device is signing out, bound to that session: call it when the
   * logout is asked. An intent only ever ends the session it was created for: when a sign-in's write,
   * queued ahead of it, stores a new session before its turn, nothing is recorded (the earlier
   * session's token is already replaced). A session stored before generations existed gets one now.
   * Resolves to whether it was recorded.
   */
  record: (): Promise<boolean> => {
    const askedAfter = storedSignIns;
    return serialized(async () => {
      if (storedSignIns !== askedAfter) return false;
      committedHere = null;
      let current = await SecureStore.getItemAsync(SESSION_GENERATION_KEY);
      if (current === null) {
        current = newGeneration();
        await SecureStore.setItemAsync(SESSION_GENERATION_KEY, current, WRITE_OPTIONS);
      }
      await SecureStore.setItemAsync(SIGN_OUT_INTENT_KEY, current, WRITE_OPTIONS);
      return true;
    }).catch(() => false);
  },

  /**
   * "pending" when the intent names the stored session. One that names another generation is no
   * intent: a later sign-in committed and could not delete it. It goes now, best effort.
   * "unreadable" when the store cannot be read: the caller must not take it for no intent. Unless
   * the stored session is the one this process committed, with no intent recorded here since
   * (#804, #798 review): then none can name it.
   */
  read: (): Promise<SignOutIntent> =>
    serialized(async () => {
      let intent: string | null;
      let current: string | null;
      try {
        intent = await SecureStore.getItemAsync(SIGN_OUT_INTENT_KEY);
        if (intent === null) return "none";
        current = await SecureStore.getItemAsync(SESSION_GENERATION_KEY);
      } catch {
        return (await isCommittedHere()) ? "none" : "unreadable";
      }
      if (intent === current) return "pending";
      await SecureStore.deleteItemAsync(SIGN_OUT_INTENT_KEY).catch(() => undefined);
      return "none";
    }),

  /** Deletes the intent; a failure leaves it for the next start, which finds no session to end. */
  clear: (): Promise<void> =>
    serialized(() => SecureStore.deleteItemAsync(SIGN_OUT_INTENT_KEY).catch(() => undefined)),
};

/**
 * The account still in its sign-up flow on this device, by id. Read with the token on restore;
 * written with a sign-up's tokens; cleared when the flow ends or the session does. Nothing here is
 * logged. Neither a failed read nor a failed delete throws: a marker that cannot be read is no
 * marker, and one that cannot be deleted is cleared again on the next restore of a finished flow.
 */
export const onboardingMarkerStorage = {
  read: (): Promise<string | null> =>
    serialized(() => SecureStore.getItemAsync(ONBOARDING_USER_KEY).catch(() => null)),

  /** Writes when `stillWanted()` holds as the write runs; resolves to whether it wrote. */
  write: (userId: string, stillWanted: () => boolean = () => true): Promise<boolean> =>
    serialized(async () => {
      if (!stillWanted()) return false;
      await SecureStore.setItemAsync(ONBOARDING_USER_KEY, userId, WRITE_OPTIONS);
      return true;
    }),

  clear: (): Promise<void> =>
    serialized(() => SecureStore.deleteItemAsync(ONBOARDING_USER_KEY).catch(() => undefined)),
};

/**
 * The language the next launch starts in (#378): the saved language of the account signed in on
 * this device, so the launch intro speaks it while the session is restored. Read once and
 * synchronously, as the app starts, so no frame waits for it; written in order with the other
 * entries. A failed read or write only means a launch in the device's language, as before.
 */
export const languageHintStorage = {
  readNow: (): string | null => {
    try {
      return SecureStore.getItem(LANGUAGE_HINT_KEY);
    } catch {
      return null;
    }
  },

  /** Keeps `language` for the next launch; `null` removes it. Never rejects. */
  write: (language: string | null): Promise<void> =>
    serialized(() =>
      language === null
        ? SecureStore.deleteItemAsync(LANGUAGE_HINT_KEY)
        : SecureStore.setItemAsync(LANGUAGE_HINT_KEY, language, WRITE_OPTIONS),
    ).catch(() => undefined),
};

/**
 * Whether the notifications pre-prompt was closed on this device. A failed read counts as not
 * closed (the card can be closed again); a failed write rejects, for the caller to log.
 */
export const notificationsPromptStorage = {
  readDismissed: (): Promise<boolean> =>
    serialized(() =>
      SecureStore.getItemAsync(NOTIFICATIONS_PROMPT_KEY).then(
        (value) => value === DISMISSED,
        () => false,
      ),
    ),

  writeDismissed: (): Promise<void> =>
    serialized(() => SecureStore.setItemAsync(NOTIFICATIONS_PROMPT_KEY, DISMISSED, WRITE_OPTIONS)),
};

/**
 * What the device records about its push token (`features/notifications/pushToken.ts` owns the
 * rules):
 * - `owed`: an account may hold `token`; its removal is not confirmed.
 * - `unanswered`: a PUT of `token` left this device and no answer to it is recorded. It may still
 *   land, so an acknowledged PUT after it does not prove who holds the token.
 * - `retired`: tokens Expo replaced, each until the server confirms its removal.
 * - `toRemove`: an account that is leaving or has left may hold the owed and retired tokens (#769),
 *   and they come off without a session. Kept while either is marked.
 * A flag or a list that holds nothing is not written.
 */
export type StoredPushToken = {
  token: string;
  owed: boolean;
  unanswered?: true;
  retired?: string[];
  toRemove?: true;
};

function parsePushToken(value: string | null): StoredPushToken | null {
  if (value === null) return null;
  try {
    const parsed: unknown = JSON.parse(value);
    if (typeof parsed !== "object" || parsed === null) return null;
    const { token, owed, unanswered, retired, toRemove } = parsed as Record<string, unknown>;
    if (typeof token !== "string" || token === "" || typeof owed !== "boolean") return null;
    const tokens = Array.isArray(retired)
      ? retired.filter((item): item is string => typeof item === "string" && item !== "")
      : [];
    return {
      token,
      owed,
      ...(unanswered === true ? { unanswered: true as const } : {}),
      ...(tokens.length > 0 ? { retired: tokens } : {}),
      ...(toRemove === true ? { toRemove: true as const } : {}),
    };
  } catch {
    return null;
  }
}

const serializePushToken = (value: StoredPushToken): string =>
  JSON.stringify({
    token: value.token,
    owed: value.owed,
    ...(value.unanswered ? { unanswered: true } : {}),
    ...(value.retired?.length ? { retired: value.retired } : {}),
    ...(value.toRemove ? { toRemove: true } : {}),
  });

/**
 * The push token's state, in one entry so a token and its `owed` flag are written together.
 * Nothing here is logged. An entry that cannot be parsed counts as no token (the app asks Expo
 * again). A read that fails rejects: the entry may be there, with an account still holding its
 * token, so the caller must not take it for no token. A failed write rejects too: nothing was
 * recorded.
 */
export const pushTokenStorage = {
  read: (): Promise<StoredPushToken | null> =>
    serialized(() => SecureStore.getItemAsync(PUSH_TOKEN_KEY).then(parsePushToken)),

  /**
   * Reads the entry and writes `change`'s answer over it in one queued step, so `change` decides
   * from what the device holds and nothing is written in between (#769): a write queued before it
   * lands first, and one queued after it sees what it wrote. Writes nothing when `change` answers
   * null or the entry already holds its answer. Resolves to what the entry holds after.
   */
  update: (
    change: (current: StoredPushToken | null) => StoredPushToken | null,
  ): Promise<StoredPushToken | null> =>
    serialized(async () => {
      const current = parsePushToken(await SecureStore.getItemAsync(PUSH_TOKEN_KEY));
      const next = change(current);
      if (next === null) return current;
      const value = serializePushToken(next);
      if (current !== null && serializePushToken(current) === value) return current;
      await SecureStore.setItemAsync(PUSH_TOKEN_KEY, value, WRITE_OPTIONS);
      return parsePushToken(value);
    }),
};

/**
 * Whose the push token is (#769): the account whose PUT of `token` last left this device, or
 * null when that account was not known. It says nothing of another token. Its own entry, next to
 * the record.
 */
export type PushTokenOwner = { token: string; account: string | null };

/**
 * The push token's owner. Nothing here is logged. An entry that cannot be parsed counts as none;
 * a read or a write that fails rejects, for the caller to decide.
 */
export const pushTokenOwnerStorage = {
  read: (): Promise<PushTokenOwner | null> =>
    serialized(async () => {
      try {
        const parsed: unknown = JSON.parse(
          (await SecureStore.getItemAsync(PUSH_TOKEN_OWNER_KEY)) ?? "null",
        );
        if (typeof parsed !== "object" || parsed === null) return null;
        const { token, account } = parsed as Record<string, unknown>;
        if (typeof token !== "string" || token === "") return null;
        return { token, account: typeof account === "string" ? account : null };
      } catch (error) {
        if (error instanceof SyntaxError) return null;
        throw error;
      }
    }),

  write: (owner: PushTokenOwner): Promise<void> =>
    serialized(() =>
      SecureStore.setItemAsync(PUSH_TOKEN_OWNER_KEY, JSON.stringify(owner), WRITE_OPTIONS),
    ),
};
