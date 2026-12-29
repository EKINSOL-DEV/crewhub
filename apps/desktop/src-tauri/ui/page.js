// The loading/error page. It calls nothing (the window has no capability); the app writes into it with a fixed word in the address (#e=<word>) and,
// for the log, by evaluating one text into #log. Every string here is fixed; the word picks one.
(function () {
  var words = {
    port: "The port Crewhub needs is already in use (is the Docker install of Crewhub running?). Quit that, or choose Crewhub > Use another port.",
    died: "The Crewhub engine stopped. Choose Crewhub > Start again. The end of its log is below.",
    timeout: "The Crewhub engine did not answer in time. Choose Crewhub > Start again, or look at the log (Crewhub > Show the log folder).",
    foreign: "Crewhub did not use its data folder because it belongs to something else (the folder is named below). Nothing was written there. Move the folder away (also if it only looks empty: the Finder leaves a hidden .DS_Store in a folder it opened), then choose Crewhub > Start again: Crewhub makes a fresh one.",
    nodata: "Crewhub could not find out where its data folder belongs (the system did not say). Nothing was started and nothing was written.",
    nobinary: "The Crewhub engine is missing from this app. Install the app again.",
    newerdata: "This Crewhub is older than your data and did not start, so nothing was changed: install the newest Crewhub from its disk image.",
    helperstuck: "Crewhub could not finish starting because a helper did not answer; choose Crewhub > Start again.",
    nolock: "Crewhub could not make sure that only one copy of it runs on its data folder, so it did not start and changed nothing. What is wrong and what to do is written below.",
    nocopy: "Crewhub could not make a safe copy of your data before the update, so it did not update it and nothing was changed. Choose Crewhub > Start again. If it keeps failing, the end of the log is below.",
    nospace: "Crewhub needs more free space on this Mac to make a safe copy of your data before the update (about twice the size of your data plus 200 MB; the number is below). Nothing was changed. Free some space, then choose Crewhub > Start again.",
    nofiles: "Uploaded files are missing, so Crewhub made no safe copy, did not update your data and changed nothing. How many, and where they belong, is written below. Did you move them? Quit Crewhub, put them back and open Crewhub again. Are they gone for good? Then choose Crewhub > Start again, and Crewhub goes on without them.",
    nodatabase: "Crewhub ran here before, but it cannot find its database now. It did not start and made no new one. Your work may still be in a copy. The user guide says how to put it back, in the part \"Is your work gone?\". Its address is below.",
    noproof: "Crewhub could not confirm that the program on its port is its own engine, so it opened nothing; choose Crewhub > Start again.",
    portbudget: "Crewhub has already held the most ports it may hold in one run, so it did not start on this one. Quit Crewhub and open it again."
  };
  // (the words of an update are not here: a build with the feature `updater` puts their sentence into this page itself, TASK-4)
  // CL-248 step 2: a progress sentence is not a problem (its own title); the app navigates to the same page with another word, so the page also reads the word again when only the hash changes
  var progress = {
    copying: "Making a safe copy of your data before the update. This can take a minute."
  };
  var message = document.getElementById("message");
  function show() {
    var match = /[#&]e=([a-z]+)/.exec(window.location.hash);
    if (match && Object.prototype.hasOwnProperty.call(progress, match[1])) {
      message.textContent = progress[match[1]];
      document.title = "Crewhub";
    } else if (match && Object.prototype.hasOwnProperty.call(words, match[1])) {
      message.textContent = words[match[1]];
      document.title = "Crewhub: problem";
    } else {
      message.textContent = "Starting ...";
      document.title = "Crewhub";
    }
  }
  window.addEventListener("hashchange", show);
  show();
})();
