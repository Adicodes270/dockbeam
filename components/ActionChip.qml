import QtQuick
import qs.Commons
import qs.Commons as Commons

// Compact icon + label action with hover, press, busy, and tone states.
Rectangle {
  id: root

  property string icon: ""
  property string label: ""
  property string tone: "normal"   // normal | primary | danger
  property bool busy: false
  property bool compact: true
  property color foreground: Commons.Color.popups.text
  property string fontFamily: Style.font.family

  signal clicked()

  readonly property bool interactive: enabled && !busy
  readonly property color toneColor: tone === "danger" ? Commons.Color.urgent
    : tone === "primary" ? Commons.Color.accent : foreground
  readonly property bool hot: mouse.containsMouse && interactive

  implicitHeight: compact ? Style.space(24) : Style.space(32)
  implicitWidth: row.implicitWidth + (compact ? Style.space(16) : Style.space(24))
  radius: Style.space(6)
  opacity: enabled ? 1 : 0.4

  color: tone === "primary"
    ? Util.alpha(toneColor, hot ? 0.32 : 0.22)
    : Util.alpha(toneColor, hot ? 0.14 : 0.05)
  border.width: 1
  border.color: Util.alpha(toneColor, hot ? 0.55 : (tone === "primary" ? 0.45 : 0.16))
  scale: mouse.pressed && interactive ? 0.97 : 1

  Behavior on color { ColorAnimation { duration: Style.duration(120) } }
  Behavior on border.color { ColorAnimation { duration: Style.duration(120) } }
  Behavior on scale { NumberAnimation { duration: Style.duration(90); easing.type: Easing.OutCubic } }

  Row {
    id: row
    anchors.centerIn: parent
    spacing: Style.space(6)

    Text {
      id: glyph
      textFormat: Text.PlainText
      anchors.verticalCenter: parent.verticalCenter
      text: root.busy ? "\u{F0772}" : root.icon
      visible: text !== ""
      color: root.toneColor
      font.family: root.fontFamily
      font.pixelSize: root.compact ? Style.font.body : Style.font.subtitle

      RotationAnimator on rotation {
        running: root.busy && !Style.reduceMotion
        from: 0; to: 360
        duration: 900
        loops: Animation.Infinite
        onRunningChanged: if (!running) glyph.rotation = 0
      }
    }

    Text {
      textFormat: Text.PlainText
      anchors.verticalCenter: parent.verticalCenter
      text: root.label
      visible: text !== ""
      color: root.tone === "normal" ? root.foreground : root.toneColor
      font.family: root.fontFamily
      font.pixelSize: root.compact ? Style.font.bodySmall : Style.font.body
      font.bold: root.tone === "primary"
    }
  }

  MouseArea {
    id: mouse
    anchors.fill: parent
    hoverEnabled: true
    cursorShape: root.interactive ? Qt.PointingHandCursor : Qt.ArrowCursor
    onClicked: if (root.interactive) root.clicked()
  }
}
