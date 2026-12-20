import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "components"

// DockBeam — Docker containers and Cloudflare quick tunnels in the bar.
//
// All Docker / systemd / cloudflared work happens in scripts/manager.py, which
// answers in JSON. The bar pill polls `list` (slowly while closed, quickly while
// the card is open or something is in flight); actions run as one-shot
// processes; a deploy runs detached so it survives a shell reload and reports
// its progress back through `list`.
BarWidget {
  id: root
  moduleName: "dockbeam"
  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  // ---- paths --------------------------------------------------------------
  readonly property string managerPath: decodeURIComponent(String(Qt.resolvedUrl("scripts/manager.py")).replace(/^file:\/\//, ""))
  readonly property string python: "/usr/bin/python3"

  // ---- state from the backend --------------------------------------------
  property var containers: []
  property var tunnels: []
  property var deploy: ({ stage: "idle" })
  property string backendError: ""
  property bool loaded: false

  // ---- local UI state -----------------------------------------------------
  property bool popupOpen: false
  property string selectedPath: ""
  property bool autoExpose: true
  property var pending: ({})        // container name -> action in flight
  property string copiedKey: ""
  property bool launchingDeploy: false

  readonly property int runningCount: containers.filter(function(c) { return c.state === "running" }).length
  readonly property int liveTunnelCount: tunnels.filter(function(t) { return t.url !== "" }).length
  readonly property var activeStages: ["preparing", "generating", "building", "starting", "exposing"]
  readonly property bool deploying: launchingDeploy || activeStages.indexOf(deploy.stage) >= 0
  readonly property bool anyPending: Object.keys(pending).length > 0
  readonly property bool tunnelWaiting: tunnels.some(function(t) { return t.url === "" })

  readonly property color fg: Commons.Color.popups.text
  readonly property color muted: Util.alpha(fg, 0.55)
  readonly property string uiFont: root.bar ? root.bar.fontFamily : Style.font.family
  readonly property string monoFont: "monospace"

  function close() { popupOpen = false }

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  // ---- backend ------------------------------------------------------------
  function refresh() {
    if (!listProc.running) listProc.running = true
  }

  function applyList(text) {
    var data
    try {
      data = JSON.parse(String(text || "").trim())
    } catch (e) {
      root.backendError = strings.t("error.backend").arg(String(text || "no output").slice(0, 160))
      return
    }
    root.loaded = true
    root.containers = Array.isArray(data.containers) ? data.containers : []
    root.tunnels = Array.isArray(data.tunnels) ? data.tunnels : []
    root.deploy = data.deploy && typeof data.deploy === "object" ? data.deploy : { stage: "idle" }
    root.backendError = data.ok === false && data.error ? strings.t("error.docker").arg(String(data.error)) : ""
    if (root.launchingDeploy && root.deploy.stage !== "idle") root.launchingDeploy = false
  }

  Process {
    id: listProc
    command: [root.python, root.managerPath, "list"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.applyList(text)
    }
    stderr: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var message = String(text || "").trim()
        if (message.length > 0) console.warn("dockbeam list: " + message.slice(0, 400))
      }
    }
  }

  Timer {
    id: pollTimer
    // Slow while idle in the bar; fast while the card is open or work is in flight.
    interval: (root.deploying || root.anyPending || root.tunnelWaiting) ? 1500 : root.popupOpen ? 3000 : 15000
    running: true
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refresh()
  }

  onPopupOpenChanged: if (popupOpen) refresh()

  // One-shot action processes, one per click.
  Component {
    id: actionComponent
    Process {
      id: proc
      property string key: ""
      property string action: ""
      running: true
      stdout: StdioCollector {
        waitForEnd: true
        onStreamFinished: root.actionFinished(proc, text)
      }
    }
  }

  function runAction(action, container) {
    if (root.pending[container]) return
    var next = Object.assign({}, root.pending)
    next[container] = action
    root.pending = next
    actionComponent.createObject(root, {
      key: container,
      action: action,
      command: [root.python, root.managerPath, action, container]
    })
  }

  function actionFinished(proc, text) {
    var next = Object.assign({}, root.pending)
    delete next[proc.key]
    root.pending = next
    try {
      var result = JSON.parse(String(text || "").trim())
      if (result.ok === false) console.warn("dockbeam " + proc.action + " " + proc.key + ": " + result.error)
    } catch (e) {}
    Qt.callLater(function() { proc.destroy() })
    root.refresh()
  }

  // ---- deploy -------------------------------------------------------------
  Process {
    id: pickProc
    command: ["zenity", "--file-selection", "--directory", "--title=DockBeam — choose a project folder"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var path = String(text || "").trim()
        if (path.length > 0 && path.length < 4096 && path.charAt(0) === "/" && path.indexOf("\n") < 0)
          root.selectedPath = path
        root.popupOpen = true
      }
    }
  }

  function chooseFolder() {
    // The card closes on outside clicks, so step aside for the dialog and come back after.
    root.popupOpen = false
    if (!pickProc.running) pickProc.running = true
  }

  function startDeploy() {
    if (root.deploying || root.selectedPath === "") return
    root.launchingDeploy = true
    launchTimeout.restart()
    var argv = [root.python, root.managerPath, "deploy", root.selectedPath]
    if (root.autoExpose) argv.push("--expose")
    Quickshell.execDetached(argv)
    root.refresh()
  }

  Timer {
    id: launchTimeout
    interval: 8000
    onTriggered: root.launchingDeploy = false
  }

  // A deploy paused at "needs-ai": the user agreed to send the project to opencode.
  function generateFiles() {
    var path = String(root.deploy.path || "")
    if (root.deploy.stage !== "needs-ai" || path === "") return
    root.launchingDeploy = true
    launchTimeout.restart()
    Quickshell.execDetached([root.python, root.managerPath, "generate", path])
    root.refresh()
  }

  // A deploy paused at "review": the user has looked at the generated files and wants to build.
  function buildReviewed() {
    var path = String(root.deploy.path || "")
    if (root.deploy.stage !== "review" || path === "") return
    root.launchingDeploy = true
    launchTimeout.restart()
    var argv = [root.python, root.managerPath, "deploy", path]
    if (root.deploy.expose === true) argv.push("--expose")
    Quickshell.execDetached(argv)
    root.refresh()
  }

  function openDeployFolder() {
    var path = String(root.deploy.path || "")
    if (path.charAt(0) !== "/" || path.indexOf("\n") >= 0) return
    root.popupOpen = false
    Quickshell.execDetached(["xdg-open", path])
  }

  function clearDeploy() {
    Quickshell.execDetached([root.python, root.managerPath, "clear-deploy"])
    root.deploy = { stage: "idle" }
  }

  function copyUrl(key, url) {
    if (!/^https:\/\/[a-z0-9-]+\.trycloudflare\.com$/.test(url)) return
    Quickshell.execDetached(["wl-copy", url])
    root.copiedKey = key
    copiedTimer.restart()
  }

  Timer {
    id: copiedTimer
    interval: 1600
    onTriggered: root.copiedKey = ""
  }

  function stageLabel(stage) {
    return strings.t("deploy.stage." + stage)
  }

  function tunnelFor(name) {
    for (var i = 0; i < root.tunnels.length; i++)
      if (root.tunnels[i].container === name) return root.tunnels[i]
    return null
  }

  // ---- bar pill -----------------------------------------------------------
  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    // Room on the right for the live dot while it shows.
    horizontalMargin: (root.liveTunnelCount > 0 || root.deploying) ? 11 : 8.5
    text: "\u{F0868} " + Commons.I18n.formatNumber(root.runningCount)
      + (root.tunnels.length > 0 ? "  \u{F0163} " + Commons.I18n.formatNumber(root.liveTunnelCount) : "")
    active: root.deploy.stage === "error"
    tooltipText: root.popupOpen ? "" : strings.t("tooltip.title") + "\n"
      + strings.t("tooltip.summary").arg(strings.tn("count.containers", root.runningCount).arg(Commons.I18n.formatNumber(root.runningCount)))
                                    .arg(strings.tn("count.tunnels", root.liveTunnelCount).arg(Commons.I18n.formatNumber(root.liveTunnelCount)))
      + (root.deploying ? "\n" + root.stageLabel(root.deploy.stage) + "…" : "")
      + "\n" + strings.t("tooltip.hint")
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.RightButton) root.refresh()
      else root.popupOpen = !root.popupOpen
    }
  }

  // Live indicator: a small dot on the pill while any tunnel is up, amber while deploying.
  StatusDot {
    visible: root.liveTunnelCount > 0 || root.deploying
    tone: root.deploying ? "starting" : "running"
    size: Style.space(5)
    anchors.top: parent.top
    anchors.right: parent.right
    anchors.topMargin: Math.round(parent.height * 0.22)
    anchors.rightMargin: Style.space(2)
  }

  // ---- popover ------------------------------------------------------------
  PopupCard {
    id: popup
    anchorItem: root
    bar: root.bar
    owner: root
    open: root.popupOpen
    contentWidth: popup.fittedContentWidth(Style.space(430))
    contentHeight: popup.fittedContentHeight(content.implicitHeight)

    Column {
      id: content
      width: parent.width
      spacing: Style.space(10)

      // Header
      Item {
        width: parent.width
        height: Math.max(titleCol.implicitHeight, refreshChip.implicitHeight)

        Row {
          spacing: Style.space(10)
          anchors.verticalCenter: parent.verticalCenter

          Rectangle {
            width: Style.space(32)
            height: width
            radius: Style.space(8)
            color: Util.alpha(Commons.Color.accent, 0.16)
            border.width: 1
            border.color: Util.alpha(Commons.Color.accent, 0.35)
            anchors.verticalCenter: parent.verticalCenter

            Text {
              textFormat: Text.PlainText
              anchors.centerIn: parent
              text: "\u{F0868}"
              color: Commons.Color.accent
              font.family: root.uiFont
              font.pixelSize: Style.font.subtitle + 3
            }
          }

          Column {
            id: titleCol
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.space(2)

            Text {
              textFormat: Text.PlainText
              text: strings.t("header.title")
              color: root.fg
              font.family: root.uiFont
              font.pixelSize: Style.font.subtitle
              font.bold: true
            }
            Text {
              textFormat: Text.PlainText
              text: strings.tn("count.containers", root.runningCount).arg(Commons.I18n.formatNumber(root.runningCount))
                + " · " + strings.tn("count.tunnels", root.liveTunnelCount).arg(Commons.I18n.formatNumber(root.liveTunnelCount))
              color: root.muted
              font.family: root.uiFont
              font.pixelSize: Style.font.caption
            }
          }
        }

        ActionChip {
          id: refreshChip
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          icon: "\u{F0709}"
          busy: listProc.running && root.popupOpen && !root.loaded
          foreground: root.fg
          fontFamily: root.uiFont
          onClicked: root.refresh()
        }
      }

      // Backend / docker error banner
      Rectangle {
        visible: root.backendError !== ""
        width: parent.width
        implicitHeight: errText.implicitHeight + Style.space(14)
        radius: Style.space(8)
        color: Util.alpha(Commons.Color.urgent, 0.12)
        border.width: 1
        border.color: Util.alpha(Commons.Color.urgent, 0.4)

        Text {
          id: errText
          textFormat: Text.PlainText
          anchors.fill: parent
          anchors.margins: Style.space(7)
          text: "\u{F05D6}  " + root.backendError
          wrapMode: Text.Wrap
          color: root.fg
          font.family: root.uiFont
          font.pixelSize: Style.font.bodySmall
        }
      }

      // a) Deploy & Host
      Section {
        title: strings.t("deploy.title")
        icon: "\u{F14DE}"
        foreground: root.fg
        fontFamily: root.uiFont

        Column {
          width: parent.width
          spacing: Style.space(10)

          Row {
            width: parent.width
            spacing: Style.space(8)

            ActionChip {
              id: chooseChip
              icon: "\u{F0770}"
              label: strings.t("deploy.choose")
              foreground: root.fg
              fontFamily: root.uiFont
              enabled: !root.deploying
              onClicked: root.chooseFolder()
            }

            Rectangle {
              width: parent.width - chooseChip.width - parent.spacing
              height: chooseChip.height
              radius: Style.space(6)
              color: Util.alpha(root.fg, 0.04)
              border.width: 1
              border.color: Util.alpha(root.fg, 0.08)

              Text {
                textFormat: Text.PlainText
                anchors.fill: parent
                anchors.leftMargin: Style.space(8)
                anchors.rightMargin: Style.space(8)
                verticalAlignment: Text.AlignVCenter
                text: root.selectedPath !== "" ? root.selectedPath : strings.t("deploy.noFolder")
                elide: Text.ElideLeft
                color: root.selectedPath !== "" ? root.fg : root.muted
                font.family: root.monoFont
                font.pixelSize: Style.font.bodySmall
                font.italic: root.selectedPath === ""
              }
            }
          }

          // Auto-expose toggle
          Item {
            width: parent.width
            height: Math.max(toggle.implicitHeight, toggleLabel.implicitHeight)

            ToggleSwitch {
              id: toggle
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
              checked: root.autoExpose
              interactive: !root.deploying
              onToggled: root.autoExpose = !root.autoExpose
            }

            Text {
              id: toggleLabel
              textFormat: Text.PlainText
              anchors.left: toggle.right
              anchors.leftMargin: Style.space(10)
              anchors.verticalCenter: parent.verticalCenter
              text: strings.t("deploy.autoExpose")
              color: root.fg
              font.family: root.uiFont
              font.pixelSize: Style.font.bodySmall

              MouseArea {
                anchors.fill: parent
                cursorShape: root.deploying ? Qt.ArrowCursor : Qt.PointingHandCursor
                onClicked: if (!root.deploying) root.autoExpose = !root.autoExpose
              }
            }
          }

          ActionChip {
            width: parent.width
            compact: false
            tone: "primary"
            icon: root.autoExpose ? "\u{F14DE}" : "\u{F03D6}"
            label: root.deploying ? (root.deploy.stage && root.deploy.stage !== "idle" ? root.stageLabel(root.deploy.stage) + "…" : strings.t("deploy.working"))
              : root.autoExpose ? strings.t("deploy.run") : strings.t("deploy.runNoExpose")
            busy: root.deploying
            enabled: root.selectedPath !== "" || root.deploying
            foreground: root.fg
            fontFamily: root.uiFont
            onClicked: root.startDeploy()
          }

          // Live status / result of the last deploy
          Rectangle {
            id: deployStatus
            readonly property string stage: root.deploy.stage || "idle"
            readonly property bool paused: stage === "needs-ai" || stage === "review"
            readonly property color toneColor: stage === "error" ? Commons.Color.urgent
              : stage === "done" ? "#4fbf72" : Commons.Color.warning
            visible: stage !== "idle" && String(root.deploy.message || "") !== ""
            width: parent.width
            implicitHeight: statusCol.implicitHeight + Style.space(16)
            radius: Style.space(8)
            color: Util.alpha(toneColor, 0.08)
            border.width: 1
            border.color: Util.alpha(toneColor, 0.28)

            Column {
              id: statusCol
              anchors.fill: parent
              anchors.margins: Style.space(8)
              spacing: Style.space(6)

              Row {
                width: parent.width
                spacing: Style.space(8)

                StatusDot {
                  anchors.verticalCenter: parent.verticalCenter
                  tone: deployStatus.stage === "done" ? "running" : deployStatus.stage === "error" ? "error" : "starting"
                }

                Text {
                  textFormat: Text.PlainText
                  width: parent.width - Style.space(16)
                  text: String(root.deploy.message || "")
                  wrapMode: Text.Wrap
                  maximumLineCount: 5
                  elide: Text.ElideRight
                  color: root.fg
                  font.family: root.uiFont
                  font.pixelSize: Style.font.bodySmall
                }
              }

              // Files opencode changed, listed so they can be checked before anything runs.
              Text {
                textFormat: Text.PlainText
                visible: deployStatus.stage === "review" && (root.deploy.files || []).length > 0
                width: parent.width
                text: (root.deploy.files || []).join("\n")
                wrapMode: Text.WrapAnywhere
                maximumLineCount: 8
                elide: Text.ElideRight
                color: root.muted
                font.family: root.monoFont
                font.pixelSize: Style.font.bodySmall
              }

              Flow {
                visible: !root.deploying
                width: parent.width
                spacing: Style.space(6)

                ActionChip {
                  visible: deployStatus.stage === "needs-ai"
                  tone: "primary"
                  icon: "\u{F0674}"
                  label: strings.t("deploy.allowAi")
                  foreground: root.fg
                  fontFamily: root.uiFont
                  onClicked: root.generateFiles()
                }
                ActionChip {
                  visible: deployStatus.stage === "review"
                  icon: "\u{F0770}"
                  label: strings.t("deploy.openFolder")
                  foreground: root.fg
                  fontFamily: root.uiFont
                  onClicked: root.openDeployFolder()
                }
                ActionChip {
                  visible: deployStatus.stage === "review"
                  tone: "primary"
                  icon: "\u{F040A}"
                  label: root.deploy.expose === true ? strings.t("deploy.buildReviewedHost") : strings.t("deploy.buildReviewed")
                  foreground: root.fg
                  fontFamily: root.uiFont
                  onClicked: root.buildReviewed()
                }

                ActionChip {
                  visible: String(root.deploy.url || "") !== ""
                  icon: root.copiedKey === "deploy" ? "\u{F012C}" : "\u{F018F}"
                  label: root.copiedKey === "deploy" ? strings.t("tunnels.copied") : strings.t("deploy.copyUrl")
                  foreground: root.fg
                  fontFamily: root.uiFont
                  onClicked: root.copyUrl("deploy", String(root.deploy.url))
                }
                ActionChip {
                  icon: "\u{F0156}"
                  label: deployStatus.paused ? strings.t("deploy.cancel") : strings.t("deploy.dismiss")
                  foreground: root.fg
                  fontFamily: root.uiFont
                  onClicked: root.clearDeploy()
                }
              }
            }
          }
        }
      }

      // b) Active Docker containers
      Section {
        title: strings.t("containers.title")
        icon: "\u{F0868}"
        count: root.containers.length
        foreground: root.fg
        fontFamily: root.uiFont

        Column {
          width: parent.width

          EmptyState {
            visible: root.containers.length === 0
            icon: "\u{F03D6}"
            title: strings.t("containers.empty")
            hint: strings.t("containers.emptyHint")
          }

          Flickable {
            visible: root.containers.length > 0
            width: parent.width
            height: Math.min(containerList.implicitHeight, Style.space(232))
            contentHeight: containerList.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            interactive: contentHeight > height

            Column {
              id: containerList
              width: parent.width
              spacing: Style.space(6)

              Repeater {
                model: root.containers

                Rectangle {
                  id: crow
                  required property var modelData
                  readonly property string name: String(modelData.name || "")
                  readonly property string busyAction: root.pending[name] || ""
                  width: containerList.width
                  implicitHeight: crowCol.implicitHeight + Style.space(16)
                  radius: Style.space(8)
                  color: rowHover.hovered ? Util.alpha(root.fg, 0.06) : Util.alpha(root.fg, 0.025)
                  border.width: 1
                  border.color: Util.alpha(root.fg, rowHover.hovered ? 0.12 : 0.06)
                  Behavior on color { ColorAnimation { duration: Style.duration(120) } }

                  HoverHandler { id: rowHover }

                  Column {
                    id: crowCol
                    anchors.fill: parent
                    anchors.margins: Style.space(8)
                    spacing: Style.space(7)

                    Row {
                      width: parent.width
                      spacing: Style.space(8)

                      StatusDot {
                        anchors.verticalCenter: parent.verticalCenter
                        tone: crow.busyAction !== "" ? "starting" : String(crow.modelData.tone || "running")
                      }

                      Column {
                        width: parent.width - Style.space(16) - portPill.width - Style.space(8)
                        spacing: Style.space(1)

                        Text {
                          textFormat: Text.PlainText
                          width: parent.width
                          text: crow.name
                          elide: Text.ElideMiddle
                          color: root.fg
                          font.family: root.uiFont
                          font.pixelSize: Style.font.body
                          font.bold: true
                        }
                        Text {
                          textFormat: Text.PlainText
                          width: parent.width
                          text: String(crow.modelData.status || "") + "  ·  " + String(crow.modelData.image || "")
                          elide: Text.ElideRight
                          color: root.muted
                          font.family: root.uiFont
                          font.pixelSize: Style.font.caption
                        }
                      }

                      Rectangle {
                        id: portPill
                        anchors.verticalCenter: parent.verticalCenter
                        height: Style.space(20)
                        width: portText.implicitWidth + Style.space(14)
                        radius: Style.space(5)
                        color: Util.alpha(root.fg, 0.06)
                        border.width: 1
                        border.color: Util.alpha(root.fg, 0.1)

                        Text {
                          id: portText
                          textFormat: Text.PlainText
                          anchors.centerIn: parent
                          text: crow.modelData.port > 0 ? ":" + crow.modelData.port : strings.t("containers.noPort")
                          color: crow.modelData.port > 0 ? root.fg : root.muted
                          font.family: root.monoFont
                          font.pixelSize: Style.font.caption
                        }
                      }
                    }

                    Row {
                      spacing: Style.space(6)
                      leftPadding: Style.space(16)

                      ActionChip {
                        icon: "\u{F04DB}"
                        label: strings.t("containers.stop")
                        tone: "danger"
                        busy: crow.busyAction === "stop-container"
                        enabled: crow.busyAction === "" || busy
                        foreground: root.fg
                        fontFamily: root.uiFont
                        onClicked: root.runAction("stop-container", crow.name)
                      }
                      ActionChip {
                        icon: "\u{F0709}"
                        label: strings.t("containers.restart")
                        busy: crow.busyAction === "restart-container"
                        enabled: crow.busyAction === "" || busy
                        foreground: root.fg
                        fontFamily: root.uiFont
                        onClicked: root.runAction("restart-container", crow.name)
                      }
                      ActionChip {
                        visible: !crow.modelData.tunneled && crow.modelData.port > 0
                        icon: "\u{F0163}"
                        label: strings.t("containers.expose")
                        tone: "primary"
                        busy: crow.busyAction === "expose"
                        enabled: crow.busyAction === "" || busy
                        foreground: root.fg
                        fontFamily: root.uiFont
                        onClicked: root.runAction("expose", crow.name)
                      }
                      Row {
                        visible: !!crow.modelData.tunneled
                        spacing: Style.space(5)
                        anchors.verticalCenter: parent.verticalCenter
                        StatusDot { anchors.verticalCenter: parent.verticalCenter; size: Style.space(6) }
                        Text {
                          textFormat: Text.PlainText
                          text: strings.t("containers.tunneled")
                          color: root.muted
                          font.family: root.uiFont
                          font.pixelSize: Style.font.caption
                        }
                      }
                    }
                  }
                }
              }
            }
          }
        }
      }

      // c) Active Cloudflare tunnels
      Section {
        title: strings.t("tunnels.title")
        icon: "\u{F0163}"
        count: root.tunnels.length
        foreground: root.fg
        fontFamily: root.uiFont

        Column {
          width: parent.width

          EmptyState {
            visible: root.tunnels.length === 0
            icon: "\u{F0164}"
            title: strings.t("tunnels.empty")
            hint: strings.t("tunnels.emptyHint")
          }

          Flickable {
            visible: root.tunnels.length > 0
            width: parent.width
            height: Math.min(tunnelList.implicitHeight, Style.space(200))
            contentHeight: tunnelList.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            interactive: contentHeight > height

            Column {
              id: tunnelList
              width: parent.width
              spacing: Style.space(6)

              Repeater {
                model: root.tunnels

                Rectangle {
                  id: trow
                  required property var modelData
                  readonly property string name: String(modelData.container || "")
                  readonly property string url: String(modelData.url || "")
                  readonly property string busyAction: root.pending[name] === "stop-tunnel" ? "stop-tunnel" : ""
                  width: tunnelList.width
                  implicitHeight: trowCol.implicitHeight + Style.space(16)
                  radius: Style.space(8)
                  color: tHover.hovered ? Util.alpha(root.fg, 0.06) : Util.alpha(root.fg, 0.025)
                  border.width: 1
                  border.color: Util.alpha(root.fg, tHover.hovered ? 0.12 : 0.06)
                  Behavior on color { ColorAnimation { duration: Style.duration(120) } }

                  HoverHandler { id: tHover }

                  Column {
                    id: trowCol
                    anchors.fill: parent
                    anchors.margins: Style.space(8)
                    spacing: Style.space(6)

                    Row {
                      width: parent.width
                      spacing: Style.space(8)

                      StatusDot {
                        anchors.verticalCenter: parent.verticalCenter
                        tone: trow.busyAction !== "" || trow.url === "" ? "starting"
                          : trow.modelData.containerRunning ? "running" : "error"
                      }
                      Text {
                        textFormat: Text.PlainText
                        width: parent.width - Style.space(16) - tPort.width - Style.space(8)
                        anchors.verticalCenter: parent.verticalCenter
                        text: trow.name + (trow.modelData.containerRunning ? "" : "  ·  " + strings.t("tunnels.containerGone"))
                        elide: Text.ElideMiddle
                        color: root.fg
                        font.family: root.uiFont
                        font.pixelSize: Style.font.body
                        font.bold: true
                      }
                      Text {
                        id: tPort
                        textFormat: Text.PlainText
                        anchors.verticalCenter: parent.verticalCenter
                        text: trow.modelData.port > 0 ? "localhost:" + trow.modelData.port : ""
                        color: root.muted
                        font.family: root.monoFont
                        font.pixelSize: Style.font.caption
                      }
                    }

                    Rectangle {
                      width: parent.width
                      height: Style.space(24)
                      radius: Style.space(5)
                      color: Util.alpha(Commons.Color.accent, 0.07)
                      border.width: 1
                      border.color: Util.alpha(Commons.Color.accent, 0.18)

                      Text {
                        textFormat: Text.PlainText
                        anchors.fill: parent
                        anchors.leftMargin: Style.space(8)
                        anchors.rightMargin: Style.space(8)
                        verticalAlignment: Text.AlignVCenter
                        text: trow.url !== "" ? trow.url : strings.t("tunnels.pending")
                        elide: Text.ElideMiddle
                        color: trow.url !== "" ? Commons.Color.accent : root.muted
                        font.family: root.monoFont
                        font.pixelSize: Style.font.bodySmall
                        font.italic: trow.url === ""
                      }
                    }

                    Row {
                      spacing: Style.space(6)

                      ActionChip {
                        enabled: trow.url !== ""
                        icon: root.copiedKey === trow.name ? "\u{F012C}" : "\u{F018F}"
                        label: root.copiedKey === trow.name ? strings.t("tunnels.copied") : strings.t("tunnels.copy")
                        tone: root.copiedKey === trow.name ? "primary" : "normal"
                        foreground: root.fg
                        fontFamily: root.uiFont
                        onClicked: root.copyUrl(trow.name, trow.url)
                      }
                      ActionChip {
                        icon: "\u{F04DB}"
                        label: strings.t("tunnels.stop")
                        tone: "danger"
                        busy: trow.busyAction !== ""
                        foreground: root.fg
                        fontFamily: root.uiFont
                        onClicked: root.runAction("stop-tunnel", trow.name)
                      }
                    }
                  }
                }
              }
            }
          }
        }
      }
    }
  }

  component EmptyState: Column {
    property string icon: ""
    property string title: ""
    property string hint: ""
    width: parent ? parent.width : 0
    spacing: Style.space(3)
    topPadding: Style.space(6)
    bottomPadding: Style.space(6)

    Text {
      textFormat: Text.PlainText
      anchors.horizontalCenter: parent.horizontalCenter
      text: parent.icon
      color: Util.alpha(root.fg, 0.3)
      font.family: root.uiFont
      font.pixelSize: Style.font.subtitle + 6
    }
    Text {
      textFormat: Text.PlainText
      anchors.horizontalCenter: parent.horizontalCenter
      text: parent.title
      color: Util.alpha(root.fg, 0.75)
      font.family: root.uiFont
      font.pixelSize: Style.font.body
    }
    Text {
      textFormat: Text.PlainText
      width: parent.width
      horizontalAlignment: Text.AlignHCenter
      wrapMode: Text.Wrap
      text: parent.hint
      color: root.muted
      font.family: root.uiFont
      font.pixelSize: Style.font.caption
    }
  }
}
