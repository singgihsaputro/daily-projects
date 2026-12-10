package com.tokosinar.kasir.data

import android.content.Context
import androidx.room.Room

object DatabaseModule {
    @Volatile private var instance: KasirDatabase? = null

    fun get(context: Context): KasirDatabase = instance ?: synchronized(this) {
        instance ?: Room.databaseBuilder(context.applicationContext, KasirDatabase::class.java, "kasir.db")
            .addMigrations(MIGRATION_2_3)
            .build()
            .also { instance = it }
    }
}
