# The JavaScript bridge is called by name from the web page, so its methods
# cannot be renamed or stripped.
-keepclassmembers class org.nokvo.dine.rider.Bridge {
    @android.webkit.JavascriptInterface <methods>;
}
