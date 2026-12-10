#include <curl/curl.h>
#include <stdio.h>
#include <stdlib.h>

/* This source builds as either C or C++. libcurl writes the JSON to stdout. */
int main(void) {
    const char *body = "{\"model\":\"claude-opus-5-5\",\"messages\":["
                       "{\"role\":\"user\",\"content\":\"Say hello.\"}]}";
    if (curl_global_init(CURL_GLOBAL_DEFAULT) != CURLE_OK) return 1;
    CURL *client = curl_easy_init();
    struct curl_slist *headers = curl_slist_append(NULL, "Content-Type: application/json");
    CURLcode result = CURLE_FAILED_INIT;
    if (client && headers) {
        const char *key = getenv("RVAGY_KEY");
        if (key && *key) {
            curl_easy_setopt(client, CURLOPT_HTTPAUTH, (long)CURLAUTH_BEARER);
            curl_easy_setopt(client, CURLOPT_XOAUTH2_BEARER, key);
        }
        curl_easy_setopt(client, CURLOPT_URL, "http://127.0.0.1:8787/v1/chat/completions");
        curl_easy_setopt(client, CURLOPT_HTTPHEADER, headers);
        curl_easy_setopt(client, CURLOPT_POSTFIELDS, body);
        curl_easy_setopt(client, CURLOPT_FAILONERROR, 1L);
        result = curl_easy_perform(client);
    }
    if (result != CURLE_OK) fprintf(stderr, "%s\n", curl_easy_strerror(result));
    if (client) curl_easy_cleanup(client);
    curl_slist_free_all(headers);
    curl_global_cleanup();
    return result == CURLE_OK ? 0 : 1;
}
