import QtQuick
import qs.Commons
import qs.Commons as Commons

// Color-coded status dot: running/live (green), starting/building (amber,
// gently pulsing), error/stopped (red).
Rectangle {
  id: root

  property string tone: "running"
  property real size: Style.space(8)

  readonly property color liveColor: "#4fbf72"
  readonly property color busyColor: Commons.Color.warning
  readonly property color errorColor: Commons.Color.urgent
  readonly property bool pulsing: tone === "starting" && !Style.reduceMotion

  width: size
  height: size
  radius: size / 2
  color: tone === "running" ? liveColor : tone === "starting" ? busyColor : errorColor

  Rectangle {
    anchors.centerIn: parent
    width: parent.width * 2
    height: width
    radius: width / 2
    color: "transparent"
    border.width: 1
    border.color: Util.alpha(root.color, 0.35)
    visible: root.tone === "running"
  }

  SequentialAnimation on opacity {
    running: root.pulsing
    loops: Animation.Infinite
    alwaysRunToEnd: true
    NumberAnimation { to: 0.35; duration: 700; easing.type: Easing.InOutSine }
    NumberAnimation { to: 1; duration: 700; easing.type: Easing.InOutSine }
  }
}
