// CI only. Issue a disposable key with the exact legacy local store implementation.
package main

import (
	"os"

	"github.com/greenpau/go-authcrunch/pkg/identity"
	"github.com/greenpau/go-authcrunch/pkg/requests"
)

func main() {
	db, err := identity.NewDatabase("users.json")
	if err != nil {
		panic("Cannot open fixture")
	}
	req := &requests.Request{}
	req.User.Username = "operator"
	req.User.Email = "operator@example.test"
	req.Key.Usage = "api"
	req.Key.Comment = "migration-test"
	if err := db.AddAPIKey(req); err != nil {
		panic("Cannot create test API key")
	}
	if err := os.WriteFile("test.key", []byte(req.Response.Payload.(string)), 0600); err != nil {
		panic("Cannot save test credential")
	}
}
