/*
 * A temporary password made in the browser (#857): the admin reads it to someone or types it
 * again, so no letter can be taken for another.
 */

/** Letters and digits without the ones that look alike: 0 O o, 1 l I. */
export const ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789";
export const GENERATED_LENGTH = 16;

/** Byte values from here up would make the alphabet's first characters likelier: drawn again. */
const FAIR_BELOW = 256 - (256 % ALPHABET.length);

/** A random password from the browser's cryptographic source, every character equally likely. */
export function generatePassword(): string {
  let password = "";
  while (password.length < GENERATED_LENGTH) {
    for (const byte of crypto.getRandomValues(new Uint8Array(GENERATED_LENGTH))) {
      if (byte < FAIR_BELOW && password.length < GENERATED_LENGTH) {
        password += ALPHABET[byte % ALPHABET.length];
      }
    }
  }
  return password;
}
