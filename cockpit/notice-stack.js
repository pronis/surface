/* How a new notice joins the row it repeats (stream.js notificationRead): the texts it carried,
   newest first and each once, the keys a click reads, and how many notices the row stands for.
   A notice sent again with the same text still counts, so five identical "Feedback from a friend"
   lines read "×5" rather than one. An update under the same `ref` replaces its earlier text
   ("started" becomes "done") and is not counted as another notice. No DOM: the node check
   (tests/support/notice_stack_check.mjs) imports it as it is. */

export function stackNotice(prior, body, key, ref) {
  if (!prior) return { bodies: [body], keys: [key], count: 1 };
  if (ref && prior.ref === ref) return { bodies: [body], keys: [...prior.keys, key], count: prior.count };
  const bodies = prior.bodies[0] === body ? prior.bodies : [body, ...prior.bodies];
  return { bodies, keys: [...prior.keys, key], count: prior.count + 1 };
}
