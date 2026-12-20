import QtQuick
import qs.Commons
import qs.Commons as Commons

// A translucent card with a small-caps header, a count badge, and content.
Rectangle {
  id: root

  property string title: ""
  property string icon: ""
  property int count: -1
  property color foreground: Commons.Color.popups.text
  property string fontFamily: Style.font.family
  default property alias content: body.data

  width: parent ? parent.width : implicitWidth
  implicitHeight: column.implicitHeight + Style.space(24)
  radius: Style.space(10)
  color: Util.alpha(foreground, 0.035)
  border.width: 1
  border.color: Util.alpha(foreground, 0.09)

  Column {
    id: column
    anchors.fill: parent
    anchors.margins: Style.space(12)
    spacing: Style.space(10)

    Row {
      width: parent.width
      spacing: Style.space(8)

      Text {
        textFormat: Text.PlainText
        text: root.icon
        visible: text !== ""
        color: Commons.Color.accent
        font.family: root.fontFamily
        font.pixelSize: Style.font.body
        anchors.verticalCenter: parent.verticalCenter
      }

      Text {
        textFormat: Text.PlainText
        text: root.title.toUpperCase()
        color: Util.alpha(root.foreground, 0.72)
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
        font.letterSpacing: 1.2
        anchors.verticalCenter: parent.verticalCenter
      }

      Rectangle {
        visible: root.count >= 0
        anchors.verticalCenter: parent.verticalCenter
        height: Style.space(16)
        width: Math.max(height, badge.implicitWidth + Style.space(10))
        radius: height / 2
        color: Util.alpha(root.foreground, 0.08)

        Text {
          id: badge
          textFormat: Text.PlainText
          anchors.centerIn: parent
          text: Commons.I18n.formatNumber(Math.max(0, root.count))
          color: Util.alpha(root.foreground, 0.7)
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
        }
      }
    }

    Item {
      id: body
      width: parent.width
      implicitHeight: childrenRect.height
      height: implicitHeight
    }
  }
}
