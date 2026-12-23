# Rules every change follows

From the Hermes catalog review (NousResearch/hermes-agent#174458). Check a change against these before it is pushed.

1. **The agent proposes, the person decides.** Anything that changes the user's files asks through Hermes's own prompt. An approval the agent can write is not an approval.
2. **What is shown is what runs.** Build a prompt from the data the action will use, bind the yes to it, and never shorten the list.
3. **Fail closed.** If something cannot be read, shown or checked, nothing happens and the user is told why.
4. **Write only in our own folder**, apart from the files the user approved.
5. **One route to an outside service**, with the host's sign-in. No development shortcuts in the package.
6. **A key goes to its own provider only.** No redirects, and never in a log or an error.
7. **Load nothing from outside the package.** Pin and checksum anything downloaded.
8. **Settings belong to the profile that is running**, not to the shared environment.
9. **Anything that sends data out is off** until the user turns it on.
10. **Support the Python versions Hermes runs**, newest included. Test on them.
11. **No version bump while a review is open** except the one that answers it.
12. **Test the update, not only the install.** Hermes swaps the page code live and keeps other modules in memory.
