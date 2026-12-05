# Tokomaju POS release rules
-keepattributes SourceFile,LineNumberTable
-renamesourcefileattribute SourceFile

# Receipt printer driver is loaded by name from settings
-keep class com.tokomaju.pos.printer.** { *; }

-dontwarn org.slf4j.impl.StaticLoggerBinder
