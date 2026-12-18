package ru.bstu.equipmentdiag.data

import retrofit2.Response
import retrofit2.http.Body
import retrofit2.http.Field
import retrofit2.http.FormUrlEncoded
import retrofit2.http.Header
import retrofit2.http.POST
import ru.bstu.equipmentdiag.model.BarcodeScanRequest
import ru.bstu.equipmentdiag.model.DiagnosticResult

interface DiagApiService {

    @POST("/api/diagnostics/scan")
    suspend fun scanBarcode(
        @Header("Authorization") authHeader: String,
        @Body request: BarcodeScanRequest
    ): Response<DiagnosticResult>

    @FormUrlEncoded
    @POST("/api/auth/login")
    suspend fun login(
        @Field("username") username: String,
        @Field("password") password: String
    ): Response<TokenResponse>
}

data class TokenResponse(
    val access_token: String,
    val token_type: String,
    val role: String,
    val username: String
)