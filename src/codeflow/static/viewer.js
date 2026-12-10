(function () {
  "use strict";
  var dataElement = document.getElementById("heimdall-view-data") || document.getElementById("graph-data");
  var data = JSON.parse(dataElement.textContent);
  var NODE_FILL = { unchanged: "#ffffff", added: "#a7e8b5", dropped: "#ffb3b3", edited: "#a9cdf5" };
  var NODE_BORDER = { unchanged: "#24292f", added: "#1a7f37", dropped: "#cf222e", edited: "#0969da" };
  var EDGE_COLOUR = { unchanged: "#8c959f", added: "#1a7f37", removed: "#cf222e" };
  var LIBRARY_TEXT = "#8c959f";

  document.getElementById("title").textContent = data.scenario;
  document.getElementById("revisions").textContent = data.revisions;
  if (!data.is_diff) {
    document.getElementById("changes-only-label").style.display = "none";
  } else if (!data.has_changes) {
    document.getElementById("no-changes").style.display = "inline-block";
  }

  var legendItems = data.is_diff
    ? [["swatch", "unchanged", "Unchanged"], ["swatch", "added", "Added"], ["swatch", "dropped", "Dropped"], ["swatch", "edited", "Code edited"],
       ["line", "unchanged", "Call"], ["line", "added", "Added call"], ["line", "removed", "Removed call"]]
    : [["swatch", "unchanged", "Function"], ["line", "unchanged", "Call"]];
  var legend = document.getElementById("legend");
  legendItems.forEach(function (item) {
    var span = document.createElement("span");
    var mark = document.createElement("span");
    mark.className = item[0];
    if (item[0] === "swatch") {
      mark.style.background = NODE_FILL[item[1]];
      mark.style.borderColor = NODE_BORDER[item[1]];
    } else {
      mark.style.borderColor = EDGE_COLOUR[item[1]];
      if (item[1] === "removed") { mark.style.borderTopStyle = "dashed"; }
    }
    span.appendChild(mark);
    span.appendChild(document.createTextNode(item[2]));
    legend.appendChild(span);
  });

  var elements = [];
  data.nodes.forEach(function (node) {
    elements.push({ group: "nodes", data: node });
  });
  data.edges.forEach(function (edge, index) {
    elements.push({ group: "edges", data: Object.assign({ id: "e" + index }, edge) });
  });

  cytoscape.use(cytoscapeDagre);
  var cy = cytoscape({
    container: document.getElementById("cy"),
    elements: elements,
    wheelSensitivity: 0.3,
    style: [
      { selector: "node", style: {
          "label": "data(label)", "shape": "round-rectangle", "width": "label", "height": "label",
          "padding": "8px", "font-size": 12, "text-valign": "center", "text-halign": "center", "color": "#24292f",
          "background-color": function (n) { return NODE_FILL[n.data("status")]; },
          "border-width": 2, "border-color": function (n) { return NODE_BORDER[n.data("status")]; } } },
      { selector: "node[?library]", style: { "font-size": 9, "color": LIBRARY_TEXT, "padding": "4px", "border-width": 1 } },
      { selector: "edge", style: {
          "curve-style": "bezier", "target-arrow-shape": "triangle", "width": 1.5, "arrow-scale": 0.9,
          "label": "data(label)", "font-size": 10, "text-background-color": "#fff", "text-background-opacity": 1,
          "line-color": function (e) { return EDGE_COLOUR[e.data("status")]; },
          "target-arrow-color": function (e) { return EDGE_COLOUR[e.data("status")]; } } },
      { selector: "edge[status = 'removed']", style: { "line-style": "dashed" } },
      { selector: ".hidden", style: { "display": "none" } },
      { selector: ".dimmed", style: { "opacity": 0.2 } },
      { selector: "node.selected", style: { "border-width": 4 } }
    ]
  });

  var changesOnly = document.getElementById("changes-only");
  var hideLibrary = document.getElementById("hide-library");

  function nodeIsVisible(node) {
    if (hideLibrary.checked && node.data("library")) { return false; }
    if (data.is_diff && changesOnly.checked && !node.data("visible_in_changes_only")) { return false; }
    return true;
  }

  function applyVisibility() {
    cy.batch(function () {
      cy.nodes().forEach(function (node) { node.toggleClass("hidden", !nodeIsVisible(node)); });
      cy.edges().forEach(function (edge) {
        edge.toggleClass("hidden", edge.source().hasClass("hidden") || edge.target().hasClass("hidden"));
      });
    });
    clearSelection();
    cy.elements().not(".hidden").layout({ name: "dagre", rankDir: "TB", nodeSep: 30, rankSep: 60, fit: true, padding: 30 }).run();
  }

  var details = document.getElementById("details");
  function clearSelection() {
    cy.elements().removeClass("dimmed selected");
    details.style.display = "none";
  }

  cy.on("tap", "node", function (event) {
    var node = event.target;
    var related = node.closedNeighborhood().not(".hidden");
    cy.elements().addClass("dimmed");
    related.removeClass("dimmed");
    node.addClass("selected");
    details.textContent = "";
    var code = document.createElement("code");
    code.textContent = node.data("id");
    details.appendChild(code);
    details.appendChild(document.createElement("br"));
    details.appendChild(document.createTextNode(
      node.data("status") + (node.data("library") ? ", library" : "") + " | callers: " + node.incomers("node").not(".hidden").length +
      ", callees: " + node.outgoers("node").not(".hidden").length));
    if (node.data("note")) {
      var note = document.createElement("div");
      note.className = "note";
      note.textContent = node.data("note");
      details.appendChild(note);
    }
    details.style.display = "block";
  });
  cy.on("tap", function (event) {
    if (event.target === cy) { clearSelection(); }
  });

  changesOnly.addEventListener("change", applyVisibility);
  hideLibrary.addEventListener("change", applyVisibility);
  applyVisibility();
})();
