package pl.scan2plan.capture.ar

import android.content.Context
import com.google.ar.core.ArCoreApk

data class ArCoreStatus(
    val available: Boolean,
    val labelPl: String,
    val canLaunchSession: Boolean,
    val isChecking: Boolean = false,
)

/**
 * Safe runtime check for Google Play Services for AR (ARCore).
 * Exposes `isChecking = true` on `UNKNOWN_CHECKING` so the UI retries cleanly on Redmi Note 15 / HyperOS.
 */
object ArCoreAvailability {
    fun check(context: Context): ArCoreStatus {
        return try {
            when (val status = ArCoreApk.getInstance().checkAvailability(context)) {
                ArCoreApk.Availability.SUPPORTED_INSTALLED -> ArCoreStatus(
                    available = true,
                    labelPl = "ARCore zainstalowane (opcjonalne — punkty zawsze UNVERIFIED).",
                    canLaunchSession = true,
                )

                ArCoreApk.Availability.SUPPORTED_APK_TOO_OLD,
                ArCoreApk.Availability.SUPPORTED_NOT_INSTALLED -> ArCoreStatus(
                    available = true,
                    labelPl = "Urządzenie wspiera ARCore, lecz Usługi Google dla AR wymagają instalacji/aktualizacji. Tryb ręczny (Parkside) działa w pełni.",
                    canLaunchSession = false,
                )

                ArCoreApk.Availability.UNKNOWN_CHECKING -> ArCoreStatus(
                    available = false,
                    labelPl = "Sprawdzanie wsparcia ARCore...",
                    canLaunchSession = false,
                    isChecking = true,
                )

                else -> ArCoreStatus(
                    available = false,
                    labelPl = "Brak wsparcia ARCore ($status) — użyj trybu ręcznego z dalmierzem Parkside.",
                    canLaunchSession = false,
                )
            }
        } catch (t: Throwable) {
            ArCoreStatus(
                available = false,
                labelPl = "Nie można sprawdzić ARCore (${t.javaClass.simpleName}) — użyj trybu ręcznego Parkside.",
                canLaunchSession = false,
            )
        }
    }
}
