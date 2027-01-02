/**
 * The cookie that says to the panel's own script which sign-in this is (#1017): a random value,
 * new at every one (`startSession`) and gone with the session (`clearSession`). Unlike the session's
 * cookies a script can read it, and that is its use: a tab notices that the session is another one
 * without a request. It opens nothing and says nothing of the session or of the person. In a file of
 * its own, since the browser reads the name too.
 */
export const READER_COOKIE = "jfi_reader";
